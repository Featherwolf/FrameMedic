"""0.4.2: files in quarantine that can't be found for a while, because a drive or share is offline. Nothing is decided about
them, and your latest answer about them counts."""
import ctypes
import os
import shutil
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import engine, store  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402
from test_replace_rules import _rename_retrying, _Rules  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None


def unused_drive() -> str | None:
    """A drive letter nothing uses. (Windows has a list of those in use: no drive is looked at.)"""
    if os.name != "nt":
        return None
    used = ctypes.windll.kernel32.GetLogicalDrives()
    return next((f"{c}:\\" for c in "ZYXWVUTSRQPONML" if not used >> (ord(c) - 65) & 1), None)


class _Offline(_Rules):
    def setUp(self):
        super().setUp()
        self.away = unused_drive()
        if not self.away:
            self.skipTest("no unused drive letter")

    def quarantined(self, i=0, status="in_progress", stage="quarantined", path=None):
        """The entry of a file that's in quarantine. path: where it came from, when that's somewhere else."""
        orig = self.files[i]
        q = os.path.join(self.qroot, "x", os.path.basename(orig))
        os.makedirs(os.path.dirname(q), exist_ok=True)
        qid = quick_id(orig)
        os.rename(orig, q)
        m = {"parent_id": 1, "item_ids": [100 + i], "file_id": 10 + i, "label": os.path.basename(orig)}
        aid = engine._record(self.con, {"pkey": key_of(orig), "path": path or orig}, m, "c1", "truncated", q, status, 1, "",
                             f"c1:{100 + i}", stage=stage)
        self.change(aid, quarantine_qid=qid)
        return self.entry(aid)

    def change(self, aid, **to):
        self.con.execute(f"UPDATE actions SET {', '.join(k + '=?' for k in to)} WHERE id=?", (*to.values(), aid))
        self.con.commit()

    def entry(self, aid) -> dict:
        """What's saved (seen by another program)."""
        con = store.connect()
        try:
            return dict(con.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone())
        finally:
            con.close()

    def status(self, *entries) -> list[str]:
        return [self.entry(a["id"])["status"] for a in entries]


class _Held(_Offline):
    """Files in quarantine that have no replacement: deleting one takes a second yes."""

    def setUp(self):
        super().setUp()
        self.ctx.arrs = {}

    def held(self, i=0, away=False, marked=False):
        """away: its drive is offline. marked: Ready to delete, with that second yes, not carried out yet."""
        a = self.quarantined(i, status="held", stage="held")
        if away:
            self.change(a["id"], quarantine_path=self.away + r"FrameMedic-quarantine\a.mkv")
        if marked:
            self.change(a["id"], delete_requested=time.time() - 60, delete_risk_ok=1, delete_qid=a["quarantine_qid"])
        return a

    def request(self, *entries, **k):
        ids = [a["id"] for a in entries]
        return engine.request_deletion(self.con, self.ctx, ids, risky_ok=ids, **k)

    def next_scan(self) -> int:
        """What it deletes: every one starts and ends with this."""
        return engine.delete_requested(self.con, self.ctx)["deleted"]

    def marked(self, *entries) -> list[bool]:
        return [bool(self.entry(a["id"])["delete_requested"] or self.entry(a["id"])["delete_risk_ok"]) for a in entries]


class TestReadyToDelete(_Held):
    def test_a_file_on_an_offline_drive_is_left_alone(self):
        """It was listed as deleted then: still on its drive, but nothing in FrameMedic led to it any more."""
        a = self.held(away=True)
        res = self.request(a)
        self.assertEqual((res["deleted"], res["waiting"], res["failed"], res["unseen"]), (0, 0, [], [a["id"]]))
        self.assertEqual((self.status(a), self.marked(a), self.entry(a["id"])["note"]), (["held"], [False], a["note"]))
        self.assertEqual([x["id"] for x in engine.quarantine_list(self.con)], [a["id"]])
        with self.assertRaisesRegex(ValueError, "can't be found right now"):
            engine.restore_action(self.con, self.ctx, a["id"])
        self.change(a["id"], quarantine_path=a["quarantine_path"])                        # (it's there again)
        self.assertEqual(self.next_scan(), 0)
        engine.restore_action(self.con, self.ctx, a["id"])
        self.assertTrue(os.path.exists(self.files[0]))

    def test_only_what_you_asked_for_is_deleted_now(self):
        a, b, c = self.held(0, away=True), self.held(1), self.held(2, marked=True)
        res = self.request(a, b)
        self.assertEqual((res["deleted"], res["unseen"], self.status(a, b, c)), (1, [a["id"]], ["held", "purged", "held"]))
        self.assertFalse(os.path.exists(b["quarantine_path"]))
        self.assertEqual((self.next_scan(), self.status(c)), (1, ["purged"]))           # (marked before: the next scan)
        d, e = self.held(3), self.held(4, marked=True)
        with mock.patch.object(engine, "RunLock", side_effect=engine.SetupError("a scan is going")):
            self.assertEqual(self.request(d)["waiting"], 1)
        self.assertEqual(self.marked(d, e), [True, True])

    def test_a_mark_never_waits_for_a_drive_to_come_back(self):
        a = self.held(away=True, marked=True)
        self.assertEqual((self.next_scan(), self.status(a), self.marked(a)), (0, ["held"], [False]))
        self.assertIn("Ready to delete again", self.entry(a["id"])["note"])
        self.change(a["id"], quarantine_path=a["quarantine_path"])
        self.assertEqual((self.next_scan(), os.path.exists(a["quarantine_path"])), (0, True))

    def test_its_drive_goes_offline_in_the_middle(self):
        a, real = self.held(), engine._quarantine_unchanged

        def unchanged(*x, **k):
            _rename_retrying(os.path.dirname(a["quarantine_path"]), os.path.join(self.qroot, "away"))
            return real(*x, **k)
        with mock.patch.object(engine, "_quarantine_unchanged", unchanged):
            res = self.request(a)
        self.assertEqual((res["deleted"], res["unseen"], res["kept"]), (0, [a["id"]], []))
        self.assertEqual((self.status(a), self.marked(a)), (["held"], [False]))

    def test_one_that_vanishes_at_the_last_moment_isnt_called_deleted(self):
        a = self.held()

        def unchanged(*x, **k):
            shutil.move(a["quarantine_path"], a["quarantine_path"] + ".away")
            return True
        with mock.patch.object(engine, "_quarantine_unchanged", unchanged):
            res = self.request(a)
        self.assertEqual((res["deleted"], [i for i, _why in res["failed"]], self.status(a)), (0, [a["id"]], ["held"]))

    def test_whether_its_gone_is_yours_to_say(self):
        """You removed it by hand, or its folder is on another disk, or a disk of a pool is missing: they look the same."""
        a, b = self.held(0), self.held(1, marked=True)
        for x in (a, b):
            os.remove(x["quarantine_path"])
        self.assertEqual((self.request(a)["unseen"], self.next_scan(), self.status(a, b)), ([a["id"]], 0, ["held"] * 2))
        self.assertEqual((engine.drop_unseen(self.con, [a["id"], b["id"]]), self.status(a, b)),
                         ([a["id"], b["id"]], ["purged"] * 2))

    def test_a_drive_thats_away_is_asked_once(self):
        """A share that's offline can take seconds to say so."""
        rows, asked, real = [self.entry(self.held(i, away=True)["id"]) for i in range(5)], [], os.path.exists
        for look in (lambda: engine.quarantine_unseen(rows), lambda: engine.quarantine_list(self.con)):
            with mock.patch.object(engine.os.path, "exists", lambda p: asked.append(str(p)) or real(p)):
                self.assertEqual(len(look()), 5)
            self.assertEqual(len([p for p in asked if p.startswith(self.away)]), 2)      # the first file, its drive
            asked.clear()

    def test_one_that_wont_come_back_can_be_taken_off_the_list(self):
        """Its drive died, or it's from another PC. An entry there kept new files at its place from being replaced."""
        a, b, c = self.held(0, away=True), self.held(1), self.held(2, away=True, marked=True)
        with mock.patch.object(engine, "RunLock", side_effect=engine.SetupError("a scan is going")), \
                self.assertRaisesRegex(ValueError, "scan"):
            engine.drop_unseen(self.con, [a["id"]])
        self.assertEqual(engine.drop_unseen(self.con, [x["id"] for x in (a, b, c)]), [a["id"], c["id"]])
        self.assertEqual((self.status(a, b, c), self.marked(c)), (["purged", "held", "purged"], [False]))
        self.assertIn("wasn't deleted", self.entry(a["id"])["note"])
        self.assertTrue(os.path.exists(b["quarantine_path"]))
        self.assertFalse(os.path.exists(os.path.join(engine.paths.log_dir(), "deletions.log")))

    def test_not_while_its_replacement_is_still_on_its_way(self):
        """It's followed until it has passed its check. (And what never came is still wanted in Sonarr/Radarr.)"""
        a, b, c = (self.held(i, away=True) for i in range(3))
        for x, status in ((a, "pending"), (b, "replaced"), (c, "needs_attention")):
            self.change(x["id"], status=status, stage="searched", restore_unmonitored="[100]")
        self.assertEqual(engine.drop_unseen(self.con, [x["id"] for x in (a, b, c)]), [c["id"]])
        self.assertEqual(self.status(a, b, c), ["pending", "replaced", "purged"])
        self.assertEqual([self.entry(x["id"])["restore_unmonitored"] for x in (a, c)], ["[100]", None])

    def test_the_database_is_free_while_a_drive_is_asked(self):
        a, b, held = self.held(0, marked=True), self.held(1, marked=True), []
        real = engine._there
        with mock.patch.object(engine, "_there", lambda *x: held.append(self.con.in_transaction) or real(*x)):
            self.assertEqual(self.next_scan(), 2)
        self.assertEqual((held, self.status(a, b)), ([False, False], ["purged", "purged"]))


class TestYourLatestAnswerCounts(_Held):
    """A mark that couldn't be carried out yet (the file was in use when the scan ended) comes with your earlier yes."""

    def test_restore(self):
        a = self.held(marked=True)
        with mock.patch.object(engine, "RunLock", side_effect=engine.SetupError("a scan is going")), \
                self.assertRaisesRegex(ValueError, "run is in progress"):
            engine.restore_action(self.con, self.ctx, a["id"])
        self.assertEqual((self.marked(a), self.next_scan(), self.status(a)), ([False], 0, ["held"]))
        b = self.held(1, away=True, marked=True)
        with self.assertRaises(ValueError):
            engine.restore_action(self.con, self.ctx, b["id"])
        self.assertEqual(self.marked(b), [False])

    def test_while_a_scan_is_about_to_delete_it(self):
        a, b = self.held(0, marked=True), self.held(1, marked=True)
        con = store.connect()
        self.addCleanup(con.close)

        def unchanged(_con, x, clicked=False):
            if x["id"] == a["id"]:
                engine.withdraw_deletion(con, [a["id"]])              # (from the window)
            else:                                                     # ... or withdrawn and asked for once more
                self.assertEqual(x["id"], b["id"])
                con.execute("UPDATE actions SET delete_requested=?, delete_risk_ok=NULL WHERE id=?", (time.time(), b["id"]))
                con.commit()
            return True
        with mock.patch.object(engine, "_quarantine_unchanged", unchanged):
            self.assertEqual(self.next_scan(), 0)
        self.assertTrue(os.path.exists(a["quarantine_path"]) and os.path.exists(b["quarantine_path"]))
        self.assertEqual(self.status(a, b), ["held", "held"])


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestTheWindow(_Held):
    def setUp(self):
        super().setUp()
        from framemedic.gui import page_replacements
        type(self).app, self.module = QApplication.instance() or QApplication([]), page_replacements
        self.page = page_replacements.ReplacementsPage(lambda: self.con, lambda: self.ctx)
        self.addCleanup(self.page.deleteLater)

    def press(self, *entries, yes=True, pick=0, safe=(), update=True) -> tuple[list, list, list]:
        """Tick these, press Ready to delete, and answer. safe: these have a good replacement. (questions, choices offered,
        messages)"""
        asked, offered, told, real = [], [], [], engine.deletion_risk
        for a in safe:
            self.change(a["id"], new_path=self.files[-1])

        def risk(con, a, ctx=None, confirmed=None):
            if a["id"] not in [x["id"] for x in safe]:
                return real(con, a, ctx, confirmed)
            if confirmed is not None:
                confirmed["good"] = a["id"]
            return ""
        if update:
            self.page.reload()
        self.page.ticked = {a["id"] for a in entries}
        with mock.patch.object(self.module, "confirm", lambda *x: asked.append(x[2]) or yes), \
                mock.patch.object(self.module, "choose", lambda *x, **k: offered.append((x[2], x[3])) or pick), \
                mock.patch.object(self.module, "info", lambda *x: told.append(x[2])), \
                mock.patch.object(engine, "deletion_risk", risk), \
                mock.patch.object(engine, "_replacement_still_fine", return_value=(True, "")), \
                mock.patch.object(engine, "_same_file", return_value=True):
            self.page.ready_to_delete()
        return asked, offered, told

    def test_files_that_cant_be_found(self):
        a, b = self.held(0, away=True), self.held(1)
        asked, _offered, told = self.press(a, b)
        self.assertEqual((len(asked), "delete 1 quarantined file" in asked[0]), (1, True), asked)
        self.assertIn("Deleted 1 file", told[0])
        self.assertIn("1 file can't be found right now", told[0])
        self.assertEqual((self.page.ticked, self.status(a, b)), ({a["id"]}, ["held", "purged"]))    # (still ticked)
        asked, offered, told = self.press(a, pick=None)                      # only that one: nothing to delete
        self.assertEqual((asked, told, offered[0][1]), ([], [], ["Take off the list"]))
        self.assertIn("Nothing is deleted", offered[0][0])
        self.assertEqual(self.status(a), ["held"])
        self.press(a, pick=0)
        self.assertEqual((self.status(a), self.page.q.rowCount(), self.page.ticked), (["purged"], 0, set()))
        c, d = self.held(2, away=True), self.held(3, away=True)
        self.change(d["id"], status="pending", stage="searched")
        _asked, offered, told = self.press(c, d)                 # one still waits for its replacement: it stays
        self.assertIn("1 more", offered[0][0])
        self.assertEqual((told, self.status(c, d)), ([], ["purged", "pending"]))
        _asked, offered, told = self.press(d)
        self.assertEqual((offered, "stays on the list" in told[0]), ([], True), told)

    def test_only_what_cant_be_found_stays_ticked(self):
        """The text says to press again then: that's never about a file you just said no to."""
        a, b, c = self.held(0, away=True), self.held(1), self.held(2)
        _asked, _offered, told = self.press(a, b, c, pick=1, safe=(b,))
        self.assertIn("press Ready to delete now", told[0])
        self.assertEqual((self.page.ticked, self.status(a, b, c)), ({a["id"]}, ["held", "purged", "held"]))

    def test_restore_ends_the_marks_of_all_you_ticked(self):
        """Not one by one: a scan that ends meanwhile deletes what's still marked."""
        a, b, left = self.held(0, marked=True), self.held(1, marked=True), []
        self.page.reload()
        self.page.ticked = {a["id"], b["id"]}
        with mock.patch.object(self.module, "confirm", return_value=True), mock.patch.object(self.module, "info"), \
                mock.patch.object(engine, "restore_action", lambda *x: left.append(self.marked(a, b)) or "no"):
            self.page.restore()
        self.assertEqual(left, [[False, False]] * 2)

    def test_what_a_scan_deleted_since_the_list_was_updated(self):
        a = self.held(marked=True)
        self.page.reload()
        self.assertEqual(self.next_scan(), 1)
        shutil.rmtree(os.path.dirname(a["quarantine_path"]), ignore_errors=True)
        asked, offered, told = self.press(a, update=False)
        self.assertEqual((asked, offered, len(told)), ([], [], 1))
        self.assertIn("nothing left to delete", told[0])
        self.assertEqual((self.page.q.rowCount(), self.page.ticked), (0, set()))

    def test_no_after_an_earlier_yes(self):
        for i, (how, answer) in enumerate((("cancelled", {"yes": False}), ("the second question closed", {"pick": None}),
                                           ("only the safe one", {"pick": 1}))):
            with self.subTest(how):
                a, b = self.held(2 * i, marked=True), self.held(2 * i + 1)
                safe = how.startswith("only")
                self.press(a, b, safe=(b,) if safe else (), **answer)
                self.assertEqual((self.status(a, b), self.marked(a)), (["held", "purged" if safe else "held"], [False]))
                self.assertEqual((self.next_scan(), os.path.exists(a["quarantine_path"])), (0, True))


if __name__ == "__main__":
    unittest.main()

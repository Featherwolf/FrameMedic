"""0.4.2: files that can't be reached for a while, because a drive or share is offline or another program has them open.
Nothing is decided about them, nothing else has to wait for them, and your latest answer about them counts."""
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

from framemedic import checks, engine, reports, settings, store  # noqa: E402
from framemedic.clients import ApiError  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402
from test_replace_rules import CORRUPT, _rename_retrying, _Rules  # noqa: E402
from test_resume import fake_probe  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    QApplication = None

DAY = 86400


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


class TestAnInterruptedReplacement(_Offline):
    def recover(self):
        engine.recover_interrupted_replacements(self.con, self.ctx)

    def scan(self) -> dict:
        s = settings.load()
        s["mode"] = "replace"
        settings.save(s)
        ctx = engine.Context(settings.load())
        ctx.arrs = {"c1": self.arr}
        checks.probe = fake_probe
        st = engine.run(ctx, respect_hours=False)
        self.assertEqual(st["status"], "completed")
        return st

    def test_a_scan_goes_on_when_the_file_cant_be_put_back(self):
        """Its library drive is offline. Every Auto-replace scan ended there, before it had checked anything."""
        a = self.quarantined(path=self.away + r"Show\Show - S01E01.mkv")
        checks.deep_check = lambda *x: {"status": "ok", "detail": "", "errors": 0}
        for _n in range(2):
            self.scan()
            now_ = self.entry(a["id"])
            self.assertEqual((now_["status"], now_["stage"]), ("in_progress", "quarantined"))
            self.assertIn("still in quarantine", now_["note"])
            self.assertIn("next run", now_["note"])
            self.assertTrue(os.path.exists(a["quarantine_path"]))
        self.change(a["id"], path=self.files[0])                 # (the drive is there again)
        self.recover()
        self.assertEqual(self.status(a), ["rolled_back"])
        self.assertTrue(os.path.exists(self.files[0]) and not os.path.exists(a["quarantine_path"]))

    def test_a_file_another_program_has_open(self):
        a = self.quarantined()
        with open(a["quarantine_path"], "r+b"):
            self.recover()
            self.assertEqual(self.status(a), ["in_progress"])
            self.assertTrue(os.path.exists(a["quarantine_path"]) and not os.path.exists(self.files[0]))
        with mock.patch.object(engine, "quick_id", return_value=None):       # (nobody else may even read it)
            self.recover()
            self.assertEqual(self.status(a), ["in_progress"])
        self.recover()
        self.assertEqual(self.status(a), ["rolled_back"])
        self.assertTrue(os.path.exists(self.files[0]))

    def test_your_mark_waits_for_the_file(self):
        """You marked it as fine while it was in quarantine. A scan that found it nowhere dropped the mark with the file."""
        a, k = self.quarantined(), key_of(self.files[0])
        store.set_override(self.con, k, "ignore")
        checks.deep_check = lambda *x: CORRUPT
        with open(a["quarantine_path"], "r+b"):
            self.scan()
        self.assertEqual(self.con.execute("SELECT user_override FROM files WHERE pkey=?", (k,)).fetchone()[0], "ignore")
        for _n in range(2):
            self.con.execute("UPDATE files SET changed_at=NULL")
            self.con.commit()
            self.scan()
        self.assertEqual(self.status(a), ["rolled_back"])
        self.assertTrue(os.path.exists(self.files[0]))
        self.assertNotIn(("delete", 10), self.arr.writes)

    def test_a_library_folder_that_isnt_there_is_never_made_anew(self):
        """Its drive letter is there, but the disk with the library isn't (or it's another one)."""
        a = self.quarantined()
        _rename_retrying(self.lib, self.lib + "-away")
        self.recover()
        self.assertEqual((self.status(a), os.path.exists(self.lib)), (["in_progress"], False))
        os.mkdir(self.lib)                                       # (the empty folder its disk is mounted in)
        self.recover()
        self.assertEqual((self.status(a), os.listdir(self.lib)), (["in_progress"], []))
        os.rmdir(self.lib)
        roots, new = self.ctx.cfg["general"]["roots"], self.lib + "-new"
        self.ctx.cfg["general"]["roots"] = {new: roots[self.lib]}                # (renamed, also under Connections)
        _rename_retrying(self.lib + "-away", new)
        self.recover()
        self.assertEqual((self.status(a), os.path.exists(self.lib)), (["in_progress"], False))
        _rename_retrying(new, self.lib)                          # no library of yours any more, but its folder is there
        self.recover()
        self.assertEqual(self.status(a), ["rolled_back"])
        self.assertTrue(os.path.exists(self.files[0]))

    def test_nor_by_restore(self):
        a, self.ctx.arrs = self.quarantined(status="needs_attention"), {}
        _rename_retrying(self.lib, self.lib + "-away")
        with self.assertRaisesRegex(ValueError, "library folder"):
            engine.restore_action(self.con, self.ctx, a["id"])
        self.assertEqual((self.status(a), os.path.exists(self.lib)), (["needs_attention"], False))
        os.mkdir(self.lib)                                       # (empty, as you may have left it: your call)
        self.addCleanup(shutil.rmtree, self.lib + "-away", True)
        engine.restore_action(self.con, self.ctx, a["id"])
        self.assertTrue(os.path.exists(self.files[0]))

    def test_the_folder_of_the_show_may_be_made_anew(self):
        """Sonarr/Radarr can be set to remove a folder that got empty, also the only one in the library."""
        a = self.quarantined()
        shutil.rmtree(os.path.dirname(self.files[0]))
        os.mkdir(os.path.join(self.lib, "Another show"))
        self.recover()
        self.assertEqual((self.status(a), os.path.exists(self.files[0])), (["rolled_back"], True))
        a = self.quarantined()
        self.con.execute("DELETE FROM files WHERE pkey<>?", (key_of(self.files[0]),))
        self.con.commit()
        shutil.rmtree(self.lib)
        os.mkdir(self.lib)
        self.recover()
        self.assertEqual((self.status(a), os.path.exists(self.files[0])), (["rolled_back"], True))

    def test_two_from_a_library_with_nothing_else_in_it(self):
        """Neither keeps the other from going back."""
        a = [self.quarantined(i, path=os.path.join(self.lib, f"Film {i}.mkv")) for i in range(2)]
        for i, x in enumerate(a):
            self.change(x["id"], pkey=key_of(os.path.join(self.lib, f"Film {i}.mkv")))
            self.con.execute("UPDATE files SET pkey=?, path=? WHERE pkey=?", (
                key_of(os.path.join(self.lib, f"Film {i}.mkv")), os.path.join(self.lib, f"Film {i}.mkv"), key_of(self.files[i])))
        self.con.execute("DELETE FROM files WHERE path NOT LIKE '%Film%'")
        self.con.commit()
        shutil.rmtree(os.path.dirname(self.files[0]))
        self.assertEqual(os.listdir(self.lib), [])
        self.recover()
        self.assertEqual((self.status(*a), sorted(os.listdir(self.lib))), (["rolled_back"] * 2, ["Film 0.mkv", "Film 1.mkv"]))

    def test_a_new_copy_came_and_the_original_cant_be_found(self):
        """Its quarantine folder is on a disk mounted in a folder, for example. It isn't called put back."""
        a, there = self.quarantined(), os.path.dirname(self.quarantined(1)["quarantine_path"])
        with open(self.files[0], "wb") as fh:
            fh.write(b"a new copy")
        _rename_retrying(there, there + "-away")
        self.recover()
        self.assertEqual(self.status(a), ["needs_attention"])
        self.assertIn("not the original", self.entry(a["id"])["note"])
        _rename_retrying(there + "-away", there)
        for _n in range(2):                                      # (from here on it's yours, also without that copy)
            self.recover()
            self.assertEqual(self.status(a), ["needs_attention"])
            if os.path.exists(self.files[0]):
                os.remove(self.files[0])
        self.assertTrue(os.path.exists(a["quarantine_path"]) and not os.path.exists(self.files[0]))
        b = self.quarantined(2)                                  # you moved it back by hand
        os.rename(b["quarantine_path"], self.files[2])
        with mock.patch.object(engine, "quick_id", return_value=None):            # (another program has it open)
            self.recover()
        self.assertEqual(self.status(b), ["in_progress"])
        self.recover()
        self.assertEqual(self.status(b), ["rolled_back"])

    def test_a_changed_file_that_was_never_moved(self):
        """Interrupted before the move, then changed by another program: nothing is missing, unless its quarantine folder is."""
        a, b = self.quarantined(0, stage="quarantining"), self.quarantined(1, stage="quarantining")
        there = os.path.dirname(a["quarantine_path"])
        for i, x in enumerate((a, b)):
            os.remove(x["quarantine_path"])
            with open(self.files[i], "wb") as fh:
                fh.write(b"changed since")
        self.change(b["id"], quarantine_path=os.path.join(there + "-away", "b.mkv"), item_key="hold:b")
        self.recover()
        self.assertEqual(self.status(a, b), ["rolled_back", "needs_attention"])

    def test_a_file_without_sonarr_or_radarr(self):
        """It isn't called held while its library is away: the original can still be there."""
        a, k = self.quarantined(stage="quarantining"), key_of(self.files[0])
        self.change(a["id"], item_key="hold:" + k)
        _rename_retrying(self.lib, self.lib + "-away")
        self.recover()
        self.assertEqual(self.status(a), ["in_progress"])
        self.assertTrue(self.con.execute("SELECT 1 FROM files WHERE pkey=?", (k,)).fetchone())
        _rename_retrying(self.lib + "-away", self.lib)
        self.recover()
        self.assertEqual(self.status(a), ["held"])

    def test_the_others_dont_wait_for_it(self):
        a = [self.quarantined(0), self.quarantined(1, path=self.away + "b.mkv"), self.quarantined(2)]
        self.recover()
        self.assertEqual(self.status(*a), ["rolled_back", "in_progress", "rolled_back"])
        self.assertEqual([os.path.exists(f) for f in self.files[:3]], [True, False, True])

    def test_each_is_saved_before_the_next(self):
        a, b, real = self.quarantined(0), self.quarantined(1), engine._put_back

        def put_back(con, x, *more):
            if x["id"] == b["id"]:
                raise KeyboardInterrupt
            return real(con, x, *more)
        with mock.patch.object(engine, "_put_back", put_back), self.assertRaises(KeyboardInterrupt):
            self.recover()
        self.con.rollback()                                      # (as when the PC restarts there)
        self.assertEqual(self.status(a, b), ["rolled_back", "in_progress"])

    def test_back_in_place_but_still_in_quarantine_too(self):
        a = self.quarantined()

        def move(src, dst, **k):
            shutil.copyfile(src, dst)
            raise engine.SourceNotRemoved("the copy couldn't be removed", True)
        with mock.patch.object(engine, "safe_move", move):
            self.recover()
        now_ = self.entry(a["id"])
        self.assertEqual((now_["status"], "put back" in now_["note"]), ("needs_attention", True))
        self.assertTrue(os.path.exists(self.files[0]) and os.path.exists(a["quarantine_path"]))
        self.assertEqual([x["id"] for x in engine.quarantine_list(self.con)], [a["id"]])       # (yours to delete)

    def test_nothing_is_decided_while_its_library_drive_is_offline(self):
        """No copy in quarantine: the original may well be where it always was."""
        for i, stage in enumerate(("start", "quarantining", "quarantined")):
            a = self.quarantined(i, stage=stage, path=self.away + "a.mkv")
            os.remove(a["quarantine_path"])
            self.recover()
            self.assertEqual(self.status(a), ["in_progress"], stage)
            self.change(a["id"], status="rolled_back")

    def test_after_a_week_its_yours(self):
        """Listed, with Restore and Ready to delete, and left as it is from then on. Until then the Dashboard counts it as in
        progress."""
        a, b, c = (self.quarantined(i, path=self.away + f"{i}.mkv") for i in range(3))
        shutil.move(b["quarantine_path"], self.files[1])                         # (it was in the library all along)
        self.recover()
        self.assertEqual(self.status(a, b), ["in_progress"] * 2)
        self.assertEqual({x["id"] for x in reports.summary(self.con)["in_progress"]}, {a["id"], b["id"], c["id"]})
        self.change(a["id"], label=None)
        report = reports.build_html(self.con)
        self.assertIn("not finished yet", report)
        self.assertNotIn("<td>None</td>", report)
        for x in (a, b, c):                                  # (a week since the first try, not since the interruption)
            self.change(x["id"], created=time.time() - 30 * DAY)
        self.recover()
        self.assertEqual(self.status(a, b, c), ["in_progress"] * 3)
        for x in (a, b, c):
            self.change(x["id"], wait_since=time.time() - 8 * DAY)
        self.recover()
        self.assertEqual(self.status(a, b, c), ["needs_attention"] * 3)
        self.assertIn("Restore", self.entry(a["id"])["note"])
        self.assertIn(a["id"], [x["id"] for x in engine.quarantine_list(self.con)])
        for i, x in enumerate((a, b, c)):                        # the drive is back
            self.change(x["id"], path=self.files[i], updated=1)
        self.recover()
        self.assertEqual(self.status(a, b, c), ["needs_attention"] * 3)
        self.assertEqual([self.entry(x["id"])["updated"] for x in (a, b, c)], [1] * 3)       # (not told every night)
        self.ctx.arrs = {}
        engine.restore_action(self.con, self.ctx, a["id"])
        self.assertTrue(os.path.exists(self.files[0]))
        self.assertEqual((engine.drop_unseen(self.con, [b["id"]]), self.status(b)), ([b["id"]], ["purged"]))

    def test_one_you_asked_to_restore_meanwhile(self):
        """(`framemedic restore`, before it was listed.) Once it's back it's left alone, like any file you restored."""
        a, b = self.quarantined(0), self.quarantined(1)
        store.set_override(self.con, key_of(self.files[0]), "replace")
        with mock.patch.object(engine, "RunLock", side_effect=engine.SetupError("a scan is going")):
            for x in (a, b):
                self.assertRaises(ValueError, engine.restore_action, self.con, self.ctx, x["id"])
        os.rename(b["quarantine_path"], self.files[1])           # (that one you moved back yourself)
        checks.deep_check = lambda *x: CORRUPT
        for _n in range(2):
            self.con.execute("UPDATE files SET changed_at=NULL")
            self.con.commit()
            self.scan()
        self.assertEqual((self.status(a, b), [os.path.exists(f) for f in self.files[:2]]), (["restored"] * 2, [True] * 2))
        self.assertFalse({("delete", 10), ("delete", 11)} & set(w for w in self.arr.writes if w[0] == "delete"))

    def test_a_replacement_called_off_whose_file_cant_go_back_at_once(self):
        """Right before the delete something changed, or Sonarr/Radarr refused it. The next scan puts the file back."""
        def refuse(_id):
            raise ApiError("refused", 409)
        real = engine.safe_move
        for i, how in enumerate(("changed", "refused")):
            f = dict(self.con.execute("SELECT * FROM files WHERE path=?", (self.files[i],)).fetchone())
            m, moves = self.arr.match(f["path"]), []

            def move(src, dst, **k):
                moves.append(dst)
                if len(moves) == 2:
                    raise OSError(1117, "The request could not be performed because of an I/O device error")
                return real(src, dst, **k)
            with mock.patch.object(engine, "safe_move", move), mock.patch.object(self.arr, "delete_file", refuse), \
                    mock.patch.object(engine, "_arr_changed", return_value="a download has started" if how == "changed" else ""):
                out = engine.replace_one(self.con, self.ctx, self.arr, f, m, "c1", "x", f"c1:{100 + i}", 0, "2026-12-30")
            self.assertEqual((out["outcome"], len(moves)), ("skipped" if how == "changed" else "error", 2), out)
            self.assertIn("stays in quarantine" if how == "changed" else "kept in quarantine", out["note"])
            a = self.entry(self.con.execute("SELECT MAX(id) FROM actions").fetchone()[0])
            self.assertEqual((a["status"], a["stage"]), ("in_progress", "quarantined"), how)
            self.assertTrue(os.path.exists(a["quarantine_path"]) and not os.path.exists(f["path"]))
            self.recover()
            self.assertEqual(self.status(a), ["rolled_back"], how)
            self.assertTrue(os.path.exists(f["path"]))
        self.assertEqual(self.arr.writes, [])

    def test_a_file_that_went_back_isnt_counted_in_quarantine(self):
        a, b = self.quarantined(0), self.quarantined(1, status="needs_attention")
        self.assertEqual(reports.summary(self.con)["quarantine_count"], 2)
        self.recover()
        self.assertEqual(self.status(a, b), ["rolled_back", "needs_attention"])
        self.assertEqual(reports.summary(self.con)["quarantine_count"], 1)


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
        self.assertTrue(all(self.entry(x["id"])["restore_asked"] for x in (a, b)))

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

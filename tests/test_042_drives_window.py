"""0.4.2: what the window, the reports and the export say about the drives. A made-up PC answers (see _fakepc)."""
import html
import os
import re
import sqlite3
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from _fakepc import DAY, PC, SMARTCTL, TB, Disk, DriveCase  # noqa: E402

from framemedic import advisor, diagnostics, drives, engine, paths, proc, reports, settings, smart, store  # noqa: E402

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
except ImportError:
    QApplication = None

_KEEP = []
POOL = {"size": 2 * TB, "model": "COVECUBE CoveFsDisk_____", "bus": 10, "letters": ["P"], "answer": "unsupported",
        "dock": ("", "{0c1d2e3f-0000-4000-8000-00aa00bb00cc}")}


class _Home(DriveCase):
    """The made-up PC with its own FrameMedic folder, settings and database."""

    def setUp(self):
        super().setUp()
        home = tempfile.mkdtemp(prefix="fm-drives-home-")
        self.tools = {"ffmpeg": "", "ffprobe": "", "smartctl": SMARTCTL}
        isdir = os.path.isdir                                       # (the made-up network folder is never looked for)
        for p in (mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home, "FRAMEMEDIC_DEMO": "1"}),
                  mock.patch("os.path.isdir", lambda path: not str(path).startswith("\\\\") and isdir(path)),
                  mock.patch.object(proc, "find_tools", side_effect=lambda *a, **k: dict(self.tools))):
            p.start()
            self.addCleanup(p.stop)
        self.con = store.connect()
        self.addCleanup(self.con.close)
        s = settings.load()
        s["smart"].update(enabled=True, pause_replacements_if_failing=True)
        s["folders"] = [{"path": "D:\\Media\\TV", "enabled": True}, {"path": "d:\\Media\\Movies", "enabled": True},
                        {"path": "E:\\Old", "enabled": False}, {"path": "\\\\nas\\d\\Media", "enabled": True}]
        settings.save(s)

    def set(self, **kw):
        s = settings.load()
        s["smart"].update(kw)
        settings.save(s)


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class _Window(_Home):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        super().setUp()
        from framemedic.gui import page_drives, theme
        self.mod = page_drives
        if not self.app.styleSheet():         # (once is enough: it restyles every window an earlier test left)
            theme.apply(self.app)
        self.asked, self.answer, self.told = [], True, []
        for name, fn in (("confirm", lambda parent, title, text, ok="", plain=False:
                          self.asked.append((title, text, ok, plain)) or self.answer),
                         ("info", lambda parent, title, text: self.told.append(text)),
                         ("error", lambda parent, title, text: self.told.append(text))):
            p = mock.patch.object(page_drives, name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.run_job = page_drives.run_job
        p = mock.patch.object(page_drives, "run_job", side_effect=self.at_once)
        p.start()
        self.addCleanup(p.stop)

    def at_once(self, owner, work, key, on_done, on_fail, busy=()):
        """Instead of run_job: the work in the background, done by the time the click is."""
        try:
            result = work()
        except Exception as e:                    # noqa: BLE001 - (as run_job does)
            return on_fail(str(e))
        on_done(result)

    def page(self):
        p = self.mod.DrivesPage(lambda: self.con)
        self.addCleanup(self._done, p)
        self.changes = 0
        p.changed.connect(self._count)
        p.reload()
        return p

    def _count(self):
        self.changes += 1

    def _done(self, p):
        p.hide()
        p.deleteLater()
        self.app.processEvents()

    def table(self, p):
        return [[p.t.item(i, j).text() for j in range(p.t.columnCount() if p.t.columnSpan(i, 0) == 1 else 1)]
                for i in range(p.t.rowCount())]

    def shown(self, w):
        """Is it shown on its page (whether or not the page itself is on screen)?"""
        return not w.isHidden()

    def pick(self, p, start):
        """Choose the drive whose name starts so."""
        i = next(i for i, row in enumerate(self.table(p)) if row[1:] and row[1].startswith(start))
        p.t.selectRow(i)
        return html.unescape(re.sub("<[^>]+>", "", p.text.text().replace("<br>", "\n")))


class TestTheDrivesPage(_Window):
    def test_the_worst_first_with_who_uses_it_and_how_much_was_checked(self):
        bad, good = Disk(10, "ZX10010K"), Disk(2, "ZX10002B", letters=["D"])
        ssd = Disk(0, "ZX10009Z", kind="nvme", letters=["C"])
        pool = Disk(7, "", **POOL)
        bad.raw[5] = 8
        self.pc = PC(ssd, good, pool, bad)
        self.check(admin=True)
        read = drives.fmt_ts(self.t)
        p = self.page()
        self.assertEqual(self.table(p), [
            ["Keep an eye on it", "Disk 10 \u00b7 Example HD16-FULL", "", read, "8 reallocated sectors"],
            ["OK", "Disk 0 \u00b7 Example NV1-FULL", "C:", read, "No problems"],
            ["OK", "Disk 2 \u00b7 Example HD16-FULL", "D: \u00b7 2 library folders", read, "No problems"],
            ["Pools and virtual disks"], ["OK", "Disk 7 \u00b7 COVECUBE CoveFsDisk", "P:", "-", "No problems"]])
        self.assertIn("SMART was read from 3 of 3 drives", p.when.text())
        self.assertFalse(self.shown(p.paused))
        self.assertFalse(self.shown(p.note))
        self.check(days=40)                                        # (without administrator rights since)
        p.reload()
        self.assertEqual([r[:1] + r[3:] for r in self.table(p)][:3], [
            ["Keep an eye on it", read, f"8 reallocated sectors (read {read[:10]})"],
            ["OK", drives.fmt_ts(self.t), "No problems"], ["Basic check only", read, "No problems in Windows' basic check"]])
        self.assertIn("SMART was read from 1 of 3 drives", p.when.text())

    def test_nothing_checked_yet(self):
        p = self.page()
        self.assertEqual(p.when.text(), "Not checked yet.")
        for w in (p.t, p.card, p.paused):
            self.assertFalse(self.shown(w))

    def test_a_pause_says_what_ends_it(self):
        d = Disk(5, "ZX10001A", letters=["D"])
        d.raw[5] = 500
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        p = self.page()
        self.assertTrue(self.shown(p.paused))
        self.assertEqual(p.paused.text(), "Replacements and automatic deletions are paused.\nDisk 5 (D:, Example "
                                          "HD16-FULL) is failing. Copy what's on it to another drive, then replace it.")
        self.set(pause_replacements_if_failing=False)
        p.reload()
        self.assertTrue(p.paused.text().startswith("Replacements carry on (pausing them is switched off in Settings > "
                                                   "Replacement).\n"), p.paused.text())
        self.set(pause_replacements_if_failing=True, enabled=False)
        p.reload()
        self.assertTrue(p.paused.text().startswith("Replacements carry on (drive checks are switched off in Settings > "
                                                   "Integrity).\n"), p.paused.text())
        self.set(enabled=True)
        self.pc.disks.remove(d)
        self.check()
        p.reload()
        self.assertEqual(p.paused.text(), "Replacements and automatic deletions are paused.\nExample HD16-FULL (serial "
                                          "ending 001A) was failing and isn't connected any more. If it's gone for "
                                          "good, choose Forget this disk.")

    def test_a_failing_drive_the_last_check_couldnt_see(self):
        """The released version saved this one under smartctl's name; now another drive has its place."""
        self.pc = PC(Disk(0, "ZX10009Z"), Disk(1, "ZX1NV005", kind="nvme"))
        self.con.execute("INSERT INTO drive_health(at,disk,model,serial,status,detail) VALUES(?,?,?,?,?,?)",
                         (self.t, "/dev/sdb", "Example NV1", "ZX1NV001", "failing", "NVMe critical warning 4 [2 TB; smartctl]"))
        self.con.commit()
        p = self.page()
        self.pick(p, "/dev/sdb")
        self.assertFalse(self.shown(p.forget_btn))
        self.assertIn("An earlier version found this: choose Check now.", p.text.text())
        self.check()
        p.reload()
        said = self.pick(p, "Example NV1 (serial ending V001)")
        self.assertIn("Example NV1 (serial ending V001) was failing and wasn't seen by the last check. ", p.paused.text())
        self.assertIn("If it's gone for good, choose Forget this disk. If it's still in this PC, quit FrameMedic", said)
        self.assertEqual((self.shown(p.forget_btn), p.forget_btn.text()), (True, "Forget this disk"))
        p.forget_btn.click()
        self.assertIn("If it's seen again, what was found counts again", self.asked[0][1])
        self.assertFalse(self.paused())
        self.assertEqual(len(self.table(p)), 2)

    def test_the_page_says_what_it_does_with_these_settings(self):
        p = self.page()
        self.assertEqual(p.sub.text(), "Checked at the start of each scan. A failing drive pauses replacements and "
                                       "automatic deletions.")
        self.set(pause_replacements_if_failing=False)
        p.reload()
        self.assertEqual(p.sub.text(), "Checked at the start of each scan.")
        self.set(pause_replacements_if_failing=True, enabled=False)
        p.reload()
        self.assertEqual(p.sub.text(), "Checked when you choose Check now.")

    def test_how_to_get_a_full_check(self):
        self.pc = PC(Disk(0, "ZX10009Z"), Disk(1, "ZX10001A"), Disk(7, "", **POOL))
        self.check()
        p = self.page()
        self.assertTrue(p.note.text().startswith("2 drives have no SMART reading from the last 30 days."))
        self.assertIn("Run as administrator", p.note.text())
        self.tools["smartctl"] = ""
        p.reload()
        self.assertIn("Settings > App > Tools", p.note.text())
        self.assertIn("smartmontools", p.note.text())
        self.tools["smartctl"] = SMARTCTL
        self.check(admin=True)
        p.reload()
        self.assertFalse(self.shown(p.note))
        self.set(enabled=False)
        p.reload()
        self.assertEqual(p.note.text(), "Drive checks at the start of each scan are switched off in Settings.")
        self.set(enabled=True)
        p.reload()
        self.assertFalse(self.shown(p.note))
        self.check()                                               # (a day later, without the rights)
        p.reload()
        self.assertFalse(self.shown(p.note))
        self.check(days=40)
        p.reload()
        self.assertTrue(self.shown(p.note))

    def test_the_drive_you_pick(self):
        d = Disk(5, "ZX10001A", letters=["D"], temp=41, hours=26298)
        d.raw.update({5: 8, 199: 3})
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check(admin=True)
        p = self.page()
        said = self.pick(p, "Disk 5")
        self.assertEqual(p.name.text(), "Disk 5 (D:, Example HD16-FULL)")
        for part in ("Keep an eye on it", "8 reallocated sectors. It replaced bad spots",
                     "3 cable (interface CRC) errors. Usually the cable", "Serial ZX10001A", "16 TB", "41 C",
                     "on for 26,298 hours (3.0 years)",
                     "Library folders: D:\\Media\\TV, d:\\Media\\Movies"):
            self.assertIn(part, said)
        said = self.pick(p, "Disk 0")
        self.assertNotIn("sectors", said)
        self.assertNotIn("Library folders", said)
        self.assertFalse(self.shown(p.seen_btn) or self.shown(p.forget_btn))

    def test_the_drive_you_picked_stays_picked(self):
        a, b, c = Disk(1, "ZX10001A"), Disk(2, "ZX10002B"), Disk(3, "ZX10003C")
        self.pc = PC(a, b, c)
        self.check()
        p = self.page()
        self.pick(p, "Disk 3")
        c.raw[197] = 7                                             # (it moves to the top)
        self.check(admin=True)
        p.reload()
        self.assertEqual((p.t.currentRow(), p.chosen["serial"]), (0, "ZX10003C"))
        self.pc.disks.remove(c)
        self.check()
        p.reload()
        self.assertEqual((p.chosen["serial"], p.name.text()), ("ZX10003C", "Example HD16-FULL (serial ending 003C)"))
        with mock.patch.object(p.t, "setRowCount") as again:       # (nothing new: the list isn't rebuilt)
            p.reload()
        again.assert_not_called()

    def test_the_details_are_of_the_highlighted_drive(self):
        """Pressing on one drive and letting go on the next highlighted that one, but showed the first one's details
        (and its buttons)."""
        ds = [Disk(i, f"ZX1000{i}{i}") for i in range(5)]
        ds[2].raw[5], ds[3].raw[5] = 8, 24
        self.pc = PC(*ds)
        self.check(admin=True)
        p = self.page()
        p.resize(1000, 900)
        p.show()
        self.app.processEvents()
        vp = p.t.viewport()

        def at(i):
            return p.t.visualItemRect(p.t.item(i, 1)).center()
        for a, b in ((0, 1), (1, 3), (3, 0)):
            QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, at(a))
            QTest.mouseMove(vp, at(a) + QPoint(3, 3))
            QTest.mouseMove(vp, at(b))
            QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, at(b))
            self.app.processEvents()
            row = p.t.selectionModel().selectedRows()[0].row()
            self.assertTrue(p.t.item(row, 1).text().startswith(p.name.text().split(" (")[0]), (a, b, p.name.text()))

    def test_the_list_stays_put_while_the_mouse_is_down(self):
        """Choosing a drive changes how high the list is: with the button still down, the drive under the mouse would
        become another one."""
        self.pc = PC(*[Disk(i, f"ZX1000{i:02}") for i in range(16)])
        self.pc.disks[3].raw[5] = 8
        self.check(admin=True)
        p = self.page()
        p.resize(1000, 700)
        p.show()
        self.app.processEvents()
        p.t.scrollToBottom()
        self.app.processEvents()
        vp, last = p.t.viewport(), p.t.rowCount() - 1
        spot = p.t.visualItemRect(p.t.item(last, 1)).center()
        with mock.patch.object(p.t_cw, "fit", side_effect=p.t_cw.fit) as fitted:
            QTest.mousePress(vp, Qt.LeftButton, Qt.NoModifier, spot)
            self.app.processEvents()
            self.assertEqual(fitted.call_count, 0)
            QTest.mouseRelease(vp, Qt.LeftButton, Qt.NoModifier, spot)
            self.app.processEvents()
            self.assertGreater(fitted.call_count, 0)
        self.assertEqual(p.t.currentRow(), last)

    def test_forgetting_a_disk_thats_gone(self):
        d = Disk(5, "ZX10001A", health=2)
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check()
        p = self.page()
        self.pick(p, "Disk 5")
        self.assertFalse(self.shown(p.forget_btn))                 # (it's there and still says so)
        self.pc.disks.remove(d)
        self.check()
        p.reload()
        self.assertTrue(self.paused())
        self.assertEqual((self.shown(p.forget_btn), p.forget_btn.text()), (True, "Forget this disk"))
        self.answer = False
        p.forget_btn.click()
        self.assertTrue(self.paused())
        title, text, ok, plain = self.asked[0]
        self.assertEqual((title, ok, plain), ("Forget this disk", "Forget this disk", True))
        self.assertIn("Forget Example HD16 (serial ending 001A)?", text)
        self.assertIn("Windows reports it's unhealthy", text)
        self.assertIn("If it's seen again, what was found counts again", text)
        self.assertIn("Replacements and automatic deletions start again", text)
        self.answer = True
        p.forget_btn.click()
        self.assertFalse(self.paused())
        self.assertEqual([r[1] for r in self.table(p)], ["Disk 0 \u00b7 Example HD16"])
        self.assertFalse(self.shown(p.paused))
        self.assertEqual((self.changes, self.told), (1, []))

    def test_forgetting_what_cant_be_read_any_more(self):
        d = Disk(5, "ZX10001A")
        d.raw.update({5: 500, 197: 4})
        self.pc = PC(d)
        self.check(admin=True)
        d.answer = "unsupported"
        p = self.page()
        self.assertFalse(self.shown(p.forget_btn))
        self.check()
        p.reload()
        self.assertFalse(self.shown(p.forget_btn))                 # (it wasn't asked with the rights that needs)
        self.check(admin=True)
        p.reload()
        self.assertEqual((self.shown(p.forget_btn), p.forget_btn.text()), (True, "Forget this finding"))
        p.forget_btn.click()
        self.assertIn("500 reallocated sectors", self.asked[0][1])
        self.assertNotIn("pending", self.asked[0][1])              # (only what will stop counting)
        self.assertFalse(self.paused())
        self.assertEqual(self.table(p)[0][0], "Keep an eye on it")

    def test_a_list_thats_out_of_date_changes_nothing(self):
        d = Disk(5, "ZX10001A", health=2)
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check()
        self.pc.disks.remove(d)
        self.check()
        p = self.page()
        self.pick(p, "Example HD16 (serial ending 001A)")
        self.pc.disks.append(d)                                    # (plugged in again and checked meanwhile)
        self.check()
        p.forget_btn.click()
        self.assertTrue(self.paused())
        self.assertIn("nothing was changed", self.told[0])
        self.assertEqual(self.table(p)[0][0], "Failing")

    def test_a_warning_youve_seen(self):
        d = Disk(5, "ZX10001A")
        d.raw[5] = 8
        self.pc = PC(d)
        self.check(admin=True)
        p = self.page()
        self.assertTrue(self.shown(p.seen_btn))
        p.seen_btn.click()
        self.assertEqual([self.table(p)[0][j] for j in (0, 4)], ["OK", "Nothing new. You've seen: 8 reallocated sectors"])
        self.assertIn("SMART was read from 1 of 1 drive.", p.when.text())
        self.assertFalse(self.shown(p.seen_btn))
        self.assertIn("8 reallocated sectors (you've seen this)", html.unescape(p.text.text()))
        d.raw[5] = 9
        self.check(admin=True)
        p.reload()
        self.assertEqual(self.table(p)[0][0], "Keep an eye on it")
        self.assertTrue(self.shown(p.seen_btn))

    def test_a_warning_of_windows_youve_seen_isnt_no_problems(self):
        d = Disk(1, "ZX10001A", health=1)
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check()
        p = self.page()
        self.assertIn("Windows reports no problems, but it can miss a failing drive. SMART tells more.",
                      self.pick(p, "Disk 0"))
        self.pick(p, "Disk 1")
        p.seen_btn.click()
        text = self.pick(p, "Disk 1")
        self.assertIn("Basic check only", text)
        self.assertIn("(you've seen this)", text)
        self.assertNotIn("no problems", text)
        self.assertIn("SMART tells more", text)
        d.answer = "unsupported"
        self.check(admin=True)
        p.reload()
        self.assertIn("Can't be read", self.table(p)[-1] + self.table(p)[0])
        self.assertNotIn("SMART tells more", self.pick(p, "Disk 1"))

    def test_quitting_ends_a_check_thats_running(self):
        self.pc = PC(Disk(0, "ZX10009Z"))
        p = self.page()
        with mock.patch.object(self.mod.smart, "check_and_record", return_value=([], True)) as check:
            p.check_now()
        stop = check.call_args.kwargs["stop"]
        self.assertFalse(stop())
        p.window()._shut_down = True
        self.assertTrue(stop())

    def test_a_drives_own_words_are_never_html(self):
        d = Disk(5, "<b>ZX</b>1A", model="<img src='x'>HD")
        self.pc = PC(d)
        self.check(admin=True)
        p = self.page()
        self.assertNotIn("<img", p.text.text())
        self.assertNotIn("<b>ZX", p.text.text())
        self.assertEqual(p.name.textFormat(), Qt.PlainText)
        self.assertEqual(p.paused.textFormat(), Qt.PlainText)
        for j in range(p.t.columnCount()):
            self.assertNotIn("<img", p.t.item(0, j).toolTip())

    def test_check_now_says_what_went_wrong(self):
        self.pc = PC(Disk(5, "ZX10001A"))
        self.check()
        p = self.page()

        def now_(result, fails=False):
            with mock.patch.object(self.mod, "run_job", side_effect=lambda owner, work, key, on_done, on_fail: (
                    on_fail("no answer") if fails else on_done(result))):
                p.btn.click()
            self.assertEqual((p.btn.isEnabled(), p.btn.text()), (True, "Check now"))
            return p.when.text()
        self.assertNotIn("check co", now_((self.rows(), True)))
        self.assertIn("couldn't be saved", now_((self.rows(), False)))
        self.assertIn("couldn't read any drive", now_(([], True)))
        self.assertIn("failed: no answer", now_(None, fails=True))
        self.assertEqual(self.changes, 4)

    def test_a_check_that_fails_again_says_so_once(self):
        self.pc = PC(Disk(5, "ZX10001A"))
        self.check()
        p = self.page()
        for _ in range(3):
            with mock.patch.object(smart, "check_and_record", side_effect=OSError("no answer")):
                p.btn.click()
        self.assertEqual(p.when.text().count("failed: no answer"), 1, p.when.text())

    def settle(self, p, w, h):
        p.resize(w, h)
        p.show()
        for _ in range(20):
            self.app.processEvents()

    def in_sight(self, p, w):
        return w.mapTo(p.room, QPoint(0, w.height())).y() <= p.room.height()

    def test_the_drive_you_pick_stays_in_sight_below_a_long_list(self):
        pools = [Disk(20 + i, "", **{**POOL, "dock": ("", f"{{0c1d2e3f-0000-4000-8000-00aa00bb00c{i}}}")}) for i in (1, 2)]
        self.pc = PC(*(Disk(i, f"ZX1000{i:02d}") for i in range(12)), *pools)
        self.pc.disks[3].raw[5] = 8
        self.check(admin=True)
        p = self.page()
        self.settle(p, 1040, 700)
        for i in (0, 6, p.t.rowCount() - 1):
            p.t.selectRow(i)
            self.app.processEvents()
            self.assertTrue(self.in_sight(p, p.card), i)
            row = p.t.visualItemRect(p.t.item(i, 0))
            self.assertTrue(p.t.viewport().rect().contains(row.center()), i)
        self.assertGreater(p.t.verticalScrollBar().maximum(), 0)
        self.assertGreater(p.t.height(), 6 * p.t.rowHeight(0))
        self.settle(p, 1040, 1100)                                 # (room for all of them)
        self.assertEqual(p.t.verticalScrollBar().maximum(), 0)
        self.assertTrue(self.in_sight(p, p.card))

    def test_a_small_window_shows_some_drives_and_scrolls(self):
        self.pc = PC(*(Disk(i, f"ZX1000{i:02d}", letters=["D"] if not i else []) for i in range(14)))
        for d in self.pc.disks:
            d.raw[5] = 500
        self.check(admin=True)
        p = self.page()
        self.settle(p, 780, 480)
        self.assertGreater(p.t.height(), 6 * p.t.rowHeight(0))
        self.assertGreater(p.text.height(), p.text.heightForWidth(p.text.width()) - 2)
        self.assertGreater(p.card.y(), p.t.parentWidget().geometry().bottom())

    def test_what_was_found_shows_beside_a_long_model_name(self):
        self.pc = PC(Disk(5, "ZX10001A", letters=["D"], model="Example Enterprise Capacity HD16 with a long name 7200rpm"))
        self.pc.disks[0].raw[5] = 8
        self.check(admin=True)
        p = self.page()
        self.settle(p, 780, 480)
        self.assertEqual(p.t.columnWidth(1), 160)                  # (its tooltip has all of it)
        self.settle(p, 1900, 480)
        self.assertGreater(p.t.columnWidth(1), 300)                # (it gets the room back)
        self.assertGreaterEqual(p.t.columnWidth(4), 300)

    def test_a_model_of_any_length_leaves_the_page_usable(self):
        self.pc = PC(Disk(5, "ZX10001A", model="Example " * 40))
        self.check()
        p = self.page()
        self.assertLess(len(p.name.text()), 90)
        self.assertTrue(p.name.wordWrap())
        self.assertLessEqual(p.minimumSizeHint().width(), 780)

    def test_the_worst_drive_is_picked_first(self):
        pool = Disk(7, "", **{**POOL, "health": 2})
        warned = Disk(2, "ZX10002B")
        warned.raw[5] = 8
        self.pc = PC(Disk(0, "ZX10009Z"), warned, pool)
        self.check(admin=True)
        p = self.page()
        self.assertTrue(p.name.text().startswith("Disk 7"), p.name.text())
        self.assertEqual(self.table(p)[p.t.currentRow()][0], "Failing")

    def test_a_drive_stays_picked_when_its_serial_reads_differently(self):
        """An administrator's check reads the drive's own serial, not the enclosure's."""
        a, b = (Disk(i, f"ZX1000{i}{i}", bus=7, size=i * TB, dock=(f"DOCK0000000{i}", f"5000C500AAAAAA0{i}")) for i in (1, 2))
        self.pc = PC(a, b)
        self.check()
        p = self.page()
        self.pick(p, "Disk 2")
        self.check(admin=True)
        p.reload()
        self.assertEqual((p.name.text()[:6], p.chosen["serial"]), ("Disk 2", "ZX100022"))

    def test_the_keyboard_gets_everywhere(self):
        d = Disk(1, "ZX10001A")
        d.raw[5] = 8
        self.pc = PC(d, Disk(7, "", **POOL))
        self.check(admin=True)
        p = self.page()
        self.settle(p, 1040, 700)
        p.t.setFocus()
        QTest.keyClick(p.t, Qt.Key_Down)                           # (past the pools' heading)
        self.assertTrue(p.name.text().startswith("Disk 7"), p.name.text())
        QTest.keyClick(p.t, Qt.Key_Up)
        self.assertTrue(p.name.text().startswith("Disk 1"), p.name.text())
        self.assertFalse(p.t.tabKeyNavigation())                   # (Tab leaves the list)

    def test_the_buttons_dont_wait_for_a_busy_database(self):
        d = Disk(5, "ZX10001A")
        d.raw[5] = 8
        self.pc = PC(d)
        self.check(admin=True)
        p = self.page()
        other = sqlite3.connect(paths.db_file())
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")                           # (a scan that's saving its results)
        t0 = time.monotonic()
        with mock.patch.object(self.mod, "run_job", self.run_job):
            p.seen_btn.click()
        self.assertLess(time.monotonic() - t0, 2)                  # (it used to wait here: 30 seconds)
        self.assertFalse(p.seen_btn.isEnabled())
        other.rollback()
        until = time.monotonic() + 30
        while not self.changes and time.monotonic() < until:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertEqual((self.changes, self.table(p)[0][0], self.told), (1, "OK", []))

    def test_a_database_that_stays_busy(self):
        d = Disk(5, "ZX10001A")
        d.raw[5] = 8
        self.pc = PC(d)
        self.check(admin=True)
        p = self.page()
        with mock.patch.object(smart, "seen", side_effect=sqlite3.OperationalError("database is locked")):
            p.seen_btn.click()
        self.assertEqual(self.told, ["Nothing was changed: a scan is saving its results. Try again in a moment."])
        self.assertEqual((self.changes, self.table(p)[0][0]), (0, "Keep an eye on it"))


class TestTheRestOfTheWindow(_Window):
    def setUp(self):
        super().setUp()
        self._avail = QSystemTrayIcon.isSystemTrayAvailable
        QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: True)
        self.addCleanup(setattr, QSystemTrayIcon, "isSystemTrayAvailable", self._avail)
        from framemedic.gui import app as gapp
        self.gapp = gapp
        for name, fn in (("first_run_hint", lambda self: None),
                         ("background_update_check", lambda self, at_start=False: None)):
            p = mock.patch.object(gapp.MainWindow, name, fn)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(QApplication, "quit", staticmethod(lambda: None))
        p.start()
        self.addCleanup(p.stop)

    def window(self):
        w = self.gapp.MainWindow()
        self.addCleanup(self._close, w)
        return w

    def _close(self, w):
        w.quit_app(force=True)
        self.gapp.shutdown_window(w)
        _KEEP.append(w)            # deleted with the application at exit, not by Python's garbage collector

    def test_the_sidebar_and_dashboard_never_show_green_for_what_wasnt_read(self):
        bad, worn, basic, ok, gone = (Disk(i, f"ZX1000{i}{i}") for i in range(1, 6))
        ok.kind, ok.bus, ok.raw = "nvme", 17, {}
        bad.health = 2
        gone.health = 2
        worn.raw[5] = 8
        self.pc = PC(bad, worn, ok, gone, Disk(7, "", **POOL))     # (the pool: only on the Drives page)
        self.check(admin=True)
        self.pc.disks.remove(gone)
        self.pc.disks.append(basic)
        self.check()
        w = self.window()
        w.update_glance()
        rows = w.side_status._rows
        rows = rows[rows.index(("header", "Drives")) + 1:]
        self.assertEqual([(r[1], r[2]) for r in rows], [
            ("Disk 1 \u00b7 Example HD16-FULL", "bad"), ("Example HD16-FULL (serial ending 0055)", "bad"),
            ("Disk 2 \u00b7 Example HD16-FULL", "warn"), ("Disk 3 \u00b7 Example HD16", "unknown"),
            ("Disk 4 \u00b7 Example HD16-FULL", "ok")])
        self.assertIn("Basic check only. No problems in Windows' basic check", rows[3][3])
        problems = w.page_errors()["drives"]
        self.assertTrue(any("Disk 1" in p and p.endswith("is failing") for p in problems), problems)
        self.assertTrue(any("serial ending 0055" in p and "isn't connected any more" in p for p in problems), problems)
        d = w.pages["dashboard"]
        d.refresh(self.con, w.ctx())
        said = re.sub("<[^>]+>", "|", d.drive_lbl.text())
        for part in ("5 drives and 1 pool, checked", "1 Failing|", "1 Failing, not connected", "1 Keep an eye on it",
                     "1 Basic check only", "2 OK"):
            self.assertIn(part, said + "|")

    def test_before_the_first_check(self):
        w = self.window()
        d = w.pages["dashboard"]
        for checks, card, side in ((True, "Each scan checks drive health first, or use Drives > Check now.",
                                    "Checked at the start of each scan"),
                                   (False, "Use Drives > Check now.", "Use Drives > Check now")):
            self.set(enabled=checks)
            w.settings_changed()
            w.update_glance(force=True)
            d.refresh(self.con, w.ctx())
            self.assertEqual(d.drive_lbl.text(), "No drive check yet. " + card)
            rows = w.side_status._rows
            self.assertEqual(rows[rows.index(("header", "Drives")) + 1][3], side)

    def test_a_drives_own_words_are_never_html_in_the_sidebar(self):
        self.pc = PC(Disk(5, "ZX10001A", model="<img src='x'>HD", health=2))
        self.check()
        w = self.window()
        w.update_badges()
        tips = [w.nav.item(i).toolTip() for i in range(w.nav.count())]
        self.assertTrue(any("is failing" in t for t in tips), tips)
        self.assertFalse(any("<img" in t for t in tips), tips)

    def test_the_open_page_follows_this_windows_own_scan(self):
        d = Disk(5, "ZX10001A")
        self.pc = PC(d)
        self.check()
        w = self.window()
        i = [key for key, *_ in self.gapp.PAGES].index("drives")
        w.show_page(i)
        p = w.pages["drives"]
        self.assertEqual(self.table(p)[0][0], "Basic check only")
        w.worker = mock.Mock(isRunning=lambda: True, stop_level=lambda: 0)
        try:
            d.health = 2
            self.check()                                           # (the scan's own drive check)
            w.update_badges()
        finally:
            w.worker = None
        self.assertEqual(self.table(p)[0][0], "Failing")

    def test_the_sidebar_follows_what_you_forget(self):
        d = Disk(5, "ZX10001A", health=2)
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check()
        self.pc.disks.remove(d)
        self.check()
        w = self.window()
        w.update_badges()
        self.assertIn("drives", w.page_errors())
        self.assertTrue(any("001A" in str(r) for r in w.side_status._rows))
        p = w.pages["drives"]
        p.reload()
        self.pick(p, "Example HD16 (serial ending 001A)")
        p.forget_btn.click()
        self.assertNotIn("drives", w.page_errors())
        self.assertFalse(any("001A" in str(r) for r in w.side_status._rows))


class TestReportsAndExport(_Home):
    def setUp(self):
        super().setUp()
        self.nv = Disk(0, "S0EXAMPLE01", kind="nvme")
        self.d = Disk(5, "ZX10001A")
        self.gone = Disk(6, "ZX10006F", health=2)
        self.d.raw[5] = 8
        self.pc = PC(self.nv, self.d, self.gone, Disk(3, "ZX10003C"))
        self.check(admin=True)
        self.pc.disks.remove(self.gone)
        self.pc.disks.append(Disk(8, "ZX10008H"))
        self.check()

    def test_the_html_report_uses_the_same_words(self):
        page = reports.build_html(self.con)
        table = page[page.index("Drive health"):]
        for words in ("Keep an eye on it", "Failing, not connected", "Basic check only", ">OK<", "8 reallocated sectors"):
            self.assertIn(words, table)
        self.assertNotIn(">healthy<", table)

    @unittest.skipIf(QApplication is None, "PySide6 not installed")
    def test_the_pdf_report_is_written(self):
        from framemedic.gui.pdf import export_pdf
        out = os.path.join(self.dir, "report.pdf")
        export_pdf(self.con, out)
        self.assertGreater(os.path.getsize(out), 5000)

    def test_an_export_hides_every_id_a_drive_has(self):
        docked = Disk(9, "ZX10009J", bus=7, dock=("DOCK0000012345", "5000C500AAAAAAAA"))
        self.pc.disks.append(docked)
        self.check(admin=True)
        ids = {v for r in self.rows() for k in ("ids", "win") for v in r["state"][k].values() if v}
        self.assertGreater(len(ids), 8)
        shown = self.nv.windows_view()["serial"]                   # (as Windows writes it: 0025_3881_...)
        d = diagnostics.deidentifier_for(settings.load(), self.con)
        for x in ids | {shown, shown.rstrip("."), "ZX10006F"}:
            self.assertNotIn(x, d.line(f"disk {x} said so"), x)
            self.assertNotIn(x.lower(), d.line(f"serial={x.lower()}").lower(), x)

    def test_an_export_hides_ids_of_digits_and_of_drives_you_forgot(self):
        usb = Disk(9, "162193420018", bus=7, health=2)
        self.pc.disks += [usb, Disk(10, "1234", bus=7)]
        self.check(admin=True)
        self.pc.disks.remove(usb)
        self.check()
        self.assertTrue(smart.forget(self.con, self.row(usb)))
        d = diagnostics.deidentifier_for(settings.load(), self.con)
        for x in (usb.serial, usb.own_id, usb.own_id.upper(), "0x" + usb.own_id, "0X" + usb.own_id.upper()):
            self.assertNotIn(x, d.line(f"id {x} said so"), x)
            self.assertNotIn("0x", d.line(f"id {x} said so").lower(), x)
        self.assertEqual(d.line("1234 files in 12345678 ms"), "1234 files in 12345678 ms")    # (a count is no id)

    def export(self, hidden):
        with mock.patch("framemedic.proc.tool_report", return_value={}):
            path = diagnostics.export(self.dir, deidentified=hidden)
        with zipfile.ZipFile(path) as z:
            return z.read("summary.txt").decode("utf-8")

    def test_the_export_lists_the_drives_as_the_page_does(self):
        for hidden in (True, False):
            said = self.export(hidden)
            part = said[said.index("Drives:"):]
            for words in ("Disk 6 (not connected): ", "missing (windows:health failing)",
                          "warning (smartctl:realloc warning 8)", "Disk 8: ", "basic"):
                self.assertIn(words, part)
            self.assertEqual("Example HD16" in part, not hidden)
            self.assertNotIn("ZX1000", said if hidden else "")

    def test_an_export_before_this_version_has_opened_the_database(self):
        self.con.execute("CREATE TABLE before AS SELECT id,at,disk,model,serial,status,detail FROM drive_health")
        self.con.execute("DROP TABLE drive_health")
        self.con.execute("ALTER TABLE before RENAME TO drive_health")
        self.con.commit()
        self.assertEqual([r["status"] for r in smart.latest(self.con)], ["failing", "warning"] + ["healthy"] * 3)
        said = self.export(True)
        self.assertIn("Disk 5: warning", said)
        self.assertNotIn("couldn't be read", said)


class TestNoticesAndTips(_Home):
    def found(self, admin=False):
        ctx = engine.Context(settings.load())
        ctx.tools = dict(self.tools)
        with mock.patch.object(advisor, "is_admin", return_value=admin):
            return advisor.findings(settings.load(), ctx, reports.summary(self.con), check_task=False)

    def test_a_drive_thats_gone_says_how_to_end_the_pause(self):
        d = Disk(5, "ZX10001A", health=2)
        self.pc = PC(Disk(0, "ZX10009Z"), d)
        self.check()
        self.pc.disks.remove(d)
        self.check()
        f = next(f for f in self.found() if "isn't connected" in f["text"])
        self.assertEqual((f["level"], f["page"]), ("problem", "drives"))
        self.assertIn("Forget this disk on the Drives page", f["text"])
        self.assertIn("paused", f["text"])
        self.assertNotIn("[", f["text"])

    def test_a_warning_says_what_to_do_about_what_was_found(self):
        d = Disk(5, "ZX10001A", letters=["D"])
        d.raw[199] = 3
        self.pc = PC(d)
        self.check(admin=True)
        self.assertFalse([f for f in self.found(admin=True) if "Disk 5" in f["text"]])      # (an old cable error)
        d.raw[199] = 9
        self.check(admin=True)
        said = next(f["text"] for f in self.found(admin=True) if "Disk 5" in f["text"])
        self.assertEqual(said, "Disk 5 (D:, Example HD16-FULL) needs watching: 9 cable (interface CRC) errors, rising. "
                               "Errors between the drive and the PC are going up. Reseat or replace its cable.")
        d.raw[5] = 8
        self.check(admin=True)
        said = next(f["text"] for f in self.found(admin=True) if "Disk 5" in f["text"])
        self.assertTrue(said.endswith("rising. Drives says what to do about each."), said)

    def test_the_tip_for_a_full_check(self):
        def tip(**kw):
            return next((f["text"] for f in self.found(**kw) if f.get("id") == "smart_basic"), None)
        self.pc = PC(Disk(0, "ZX10009Z"), Disk(1, "ZX10001A"), Disk(7, "", **POOL))
        self.check()
        self.assertIn("2 drives had only Windows' basic check in the last 30 days", tip())
        self.assertIsNone(tip(admin=True))
        self.check(admin=True)
        self.assertIsNone(tip())
        self.check()                                               # (basic again a day later: SMART is recent enough)
        self.assertIsNone(tip())
        self.check(days=31)
        self.assertIn("2 drives", tip())
        self.pc.disks[1].answer = "unsupported"                    # (an enclosure that doesn't pass SMART on)
        self.check(admin=True)
        self.assertIsNone(tip())


if __name__ == "__main__":
    unittest.main()

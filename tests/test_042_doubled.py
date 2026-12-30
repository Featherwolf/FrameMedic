"""0.4.2: a library folder that's listed more than once under Connections. FrameMedic can't tell which Sonarr or Radarr to
ask, so it replaces nothing there. It says so now, and importing from Kometa no longer brings it about."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import advisor, credstore, engine, settings  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication, QLabel
except ImportError:
    QApplication = None

SAID = "listed more than once"
KEY = "0123456789abcdef0123456789abcdef"


class _Doubled(_Rules):
    def again(self, path=None, local="", plain=None, mode="replace", twice=False, **change) -> dict:
        """The settings, with the same Sonarr connected a second time (by the PC's name or IP address, say). plain: a folder
        that's also listed without Sonarr or Radarr."""
        s = settings.load()
        s["mode"] = mode
        s["connections"].append({**settings.new_connection("sonarr", url="http://192.0.2.10:8989"), "id": "c2",
                                 "libraries": [{"path": path or self.lib, "local": local, "enabled": True}], **change})
        if plain:
            s["folders"] = [{"path": plain, "enabled": True}]
        if twice:
            s["connections"][0]["libraries"].append({"path": self.lib.upper(), "local": "", "enabled": True})
        return s

    def context(self, s) -> engine.Context:
        settings.save(s)
        ctx = engine.Context(settings.load())
        ctx.arrs = {"c1": self.arr, "c2": self.arr}
        return ctx


class TestItSaysSo(_Doubled):
    def notices(self, s) -> list[dict]:
        found = advisor.findings(s, engine.Context(s), {"counts": {}, "runs": []}, check_task=False)
        return [f for f in found if f["text"].startswith("Nothing is replaced in")]

    def test_on_the_dashboard(self):
        self.assertEqual(self.notices(settings.load()), [])
        one, = self.notices(self.again())
        self.assertEqual((one["level"], one["page"]), ("problem", "connections"))
        self.assertIn(self.lib, one["text"])
        self.assertIn("you added last", one["text"])                  # (the older one may still have files in quarantine)
        self.assertEqual(self.notices(self.again(mode="report"))[0]["level"], "warning")
        s = self.again()
        for c in s["connections"]:
            c["libraries"].append({"path": self.qroot, "local": "", "enabled": True})
        self.assertIn("2 library folders", self.notices(s)[0]["text"])

    def test_the_advice_never_costs_you_the_only_connected_one(self):
        """A connection added last is the one to keep when the other entry is scan only, or has no Sonarr or Radarr."""
        s = self.again()
        s["connections"][0]["connected"] = False
        for s in (s, self.again(enabled=False, plain=self.lib)):
            one, = self.notices(s)
            self.assertIn("also listed as scan only, or without Sonarr or Radarr. Untick it there", one["text"])
            self.assertNotIn("remove", one["text"])
        s = self.again()                                              # both at once: each with its own advice
        s["folders"] = [{"path": self.qroot, "enabled": True}]
        s["connections"][0]["libraries"].append({"path": self.qroot, "local": "", "enabled": True})
        self.assertEqual([self.lib in f["text"] for f in self.notices(s)], [True, False])
        one, = self.notices(self.again(plain=self.lib))               # three times: first the one that isn't connected
        self.assertIn("Untick it there", one["text"])

    def test_wherever_a_connected_folder_isnt_replaced_because_of_it(self):
        inside = os.path.dirname(self.files[0])
        for what, s, doubled in (
                ("the same, written another way", self.again(self.lib.upper() + os.sep), True),
                ("the same, as Docker knows it", self.again("/tv", local=self.lib), True),
                ("a second one that's scan only", self.again(connected=False), True),
                ("a second one that's off", self.again(enabled=False), False),
                ("a second one without folders", self.again(libraries=[]), False),
                ("one inside the other", self.again(inside), False),
                ("one connection that has it twice", self.again(enabled=False, twice=True), False),
                ("also without Sonarr or Radarr", self.again(enabled=False, plain=self.lib), True)):
            self.assertEqual([len(sum(settings.doubled_folders(s, resolve=on), [])) for on in (True, False)], [doubled] * 2, what)
            self.assertEqual(settings.owner_of(s, self.files[0]) == "", doubled, what)
        s = self.again(connected=False, plain=self.lib)               # nothing's connected: as you chose
        s["connections"][0]["connected"] = False
        self.assertEqual(settings.doubled_folders(s), ([], []))

    def test_through_a_link(self):
        import _winapi
        link = os.path.join(self.home, "link")
        _winapi.CreateJunction(self.lib, link)
        self.addCleanup(os.rmdir, link)
        s = self.again(link)
        self.assertEqual((len(settings.doubled_folders(s)[0]), settings.owner_of(s, self.files[0])), (1, ""))
        self.assertEqual(settings.doubled_folders(s, resolve=False), ([], []))   # (the window never looks at the disk)
        s["replace"].update(without_arr="quarantine")
        ctx, real, asked = self.context(s), settings.owner_lookup, []

        def later(s_):                       # (its disk wakes up after the plan has begun: before, it's a folder of its own)
            asked.append(1)
            return real(s_) if len(asked) > 1 else lambda path: ("c1", [(settings._real(self.lib), "c1")])
        self.confirm(CORRUPT)
        with mock.patch.object(settings, "owner_lookup", later):
            out = engine.plan_replacements(self.con, ctx, act=True, limit=2)
        self.assertIn("reported", {o["outcome"] for o in out})
        self.assertNotIn("held", {o["outcome"] for o in out})

    def test_in_a_scan(self):
        ctx = self.context(self.again())
        with self.assertLogs(engine.log, "WARNING") as logs:          # (it plans twice, and the limit is used up already)
            out = engine.plan_replacements(self.con, ctx, act=True, before_checks=True)
            engine.plan_replacements(self.con, ctx, act=True, limit=0)
        self.assertEqual({(o["outcome"], SAID in o["note"]) for o in out}, {("reported", True)})
        said = [m for m in logs.output if SAID in m]
        self.assertEqual((self.arr.writes, len(said), f"{len(self.files)} corrupt files" in said[0]), ([], 1, True))
        self.assertIn(SAID, engine.arr_page(ctx, self.files[0]))
        s = settings.load()                                           # (files in a folder inside it that has an owner aren't meant)
        s["connections"].append({**s["connections"][1], "id": "c3", "libraries": [
            {"path": os.path.dirname(self.files[0]), "local": "", "enabled": True}]})
        with self.assertNoLogs(engine.log, "WARNING"):
            engine.plan_replacements(self.con, self.context(s), act=True, limit=0)

    def test_never_held_in_quarantine_instead(self):
        """That's for folders without a Sonarr/Radarr: here the files would only have disappeared."""
        self.confirm(CORRUPT)
        inside = os.path.dirname(self.files[0])
        nested = self.again(enabled=False, plain=self.lib)
        nested["connections"][0]["libraries"] = [{"path": inside, "local": "", "enabled": True}]
        for what, s, outcomes in (
                ("two connections", self.again(), {"reported"}),
                ("two, and without one as well", self.again(plain=self.lib), {"reported"}),
                ("a folder without one inside", self.again(plain=inside), {"reported"}),
                ("a connected one inside", self.again(inside, plain=self.lib), {"reported"}),
                ("one connection, inside a folder without one", nested, {"held"})):       # (as you chose for that folder)
            s["replace"].update(without_arr="quarantine", max_per_run=99, max_per_day=99)
            out = engine.plan_replacements(self.con, self.context(s), act=True)
            self.assertEqual({o["outcome"] for o in out}, outcomes, what)
            self.assertEqual([os.path.exists(f) for f in self.files], [outcomes == {"reported"}] * len(self.files), what)

    def test_held_as_you_chose_where_nothing_is_connected(self):
        self.confirm(CORRUPT)
        s = self.again(connected=False)                               # (listed twice, but scan only both times)
        s["connections"][0]["connected"] = False
        s["replace"].update(without_arr="quarantine", max_per_run=99, max_per_day=99)
        self.assertEqual({o["outcome"] for o in engine.plan_replacements(self.con, self.context(s), act=True)}, {"held"})

    def test_a_folder_without_sonarr_or_radarr_is_no_mistake(self):
        s = settings.load()
        s["connections"], s["folders"] = [], [{"path": self.lib, "enabled": True}]
        with self.assertNoLogs(engine.log, "WARNING"):
            ctx = self.context(s)
            out = engine.plan_replacements(self.con, ctx, act=True)
        self.assertEqual({(o["outcome"], "no Sonarr/Radarr connection" in o["note"]) for o in out}, {("reported", True)})
        self.assertIn("isn't connected", engine.arr_page(ctx, self.files[0]))


@unittest.skipIf(QApplication is None, "PySide6 not installed")
class TestConnections(_Doubled):
    def setUp(self):
        super().setUp()
        from framemedic.gui import page_connections
        type(self).app, self.pc = QApplication.instance() or QApplication([]), page_connections

    def test_the_page_says_so_too(self):
        page = self.pc.ConnectionsPage()
        self.addCleanup(page.deleteLater)
        said = lambda: [(w.objectName(), self.lib in w.text()) for w in page.findChildren(QLabel)
                        if w.text().startswith("Nothing is replaced in") and not w.parent().isHidden()]
        self.assertEqual(said(), [])
        for mode, looks in (("replace", "bannerErr"), ("report", "bannerWarn")):          # (as on the Dashboard)
            s = self.again(mode=mode)
            s["connections"] = [s["connections"][0], s["connections"][-1]]
            settings.save(s)
            page.reload()
            self.assertEqual(said(), [(looks, True)])

    def test_not_among_the_folders_to_hold_files_from(self):
        """(On Connections and in the setup wizard: files there are only reported.)"""
        inside, s = os.path.dirname(self.files[0]), self.again(connected=False)
        self.assertEqual(settings.unlinked_roots(s), [])
        s["folders"] = [{"path": inside, "enabled": True}, {"path": self.qroot, "enabled": True}]
        self.assertEqual(settings.unlinked_roots(s), [self.qroot])    # (any other folder stays)
        s["connections"].pop(0)
        self.assertEqual(settings.unlinked_roots(s), [self.lib, inside, self.qroot])

    def test_the_question_when_you_add_one_by_hand(self):
        d, asked = self.pc.ConnectionDialog(self.again()["connections"][-1]), []
        self.addCleanup(d.deleteLater)
        d.key.setText(KEY)
        with mock.patch.object(self.pc, "confirm", lambda *x: asked.append(x[2]) or False):
            d.save()
        self.assertEqual(len(asked), 1)
        self.assertIn("If it's the same folder", asked[0])

    # ---- Import from Kometa
    def kometa(self, folders, url="http://192.0.2.10:8989", more="") -> tuple:
        """What it says, how many keys were saved, and how many connections there are now."""
        cfg = os.path.join(self.home, "config.yml")
        with open(cfg, "w", encoding="utf-8") as f:
            f.write(f"sonarr:\n  url: {url}\n  token: {KEY}\n{more}")
        with mock.patch.object(self.pc.Arr, "root_folders", return_value=[{"path": p} for p in folders]) as asked, \
                mock.patch.object(credstore, "set_connection_key") as key:
            got = self.pc.import_kometa_file(cfg)
        self.asked = asked.call_count
        return {k: v for k, v in got.items() if v}, key.call_count, len(settings.load()["connections"])

    def test_the_import_leaves_out_a_server_thats_there(self):
        plex = f"plex:\n  url: http://192.0.2.10:32400\n  token: {KEY}\n"
        self.addCleanup(credstore._memory.clear)
        self.assertEqual(self.kometa([self.lib, self.qroot], more=plex), ({"there": ["Sonarr"], "added": ["Plex token"]}, 0, 1))
        self.assertTrue(settings.load()["plex"]["enabled"])
        s = settings.load()                                           # (in Docker: the folder as Sonarr knows it)
        s["connections"][0]["libraries"] = [{"path": "/tv", "local": self.lib, "enabled": True}]
        settings.save(s)
        self.assertEqual(self.kometa(["/tv/"]), ({"there": ["Sonarr"]}, 0, 1))

    def test_the_import_adds_any_other(self):
        self.assertEqual(self.kometa([self.qroot]), ({"added": ["Sonarr"]}, 1, 2))
        self.assertEqual(settings.doubled_folders(settings.load()), ([], []))
        for change in ({"enabled": False}, {"kind": "radarr"}):       # (one you switched off; one for films)
            s = settings.load()
            s["connections"] = [{**s["connections"][0], "enabled": True, **change}]
            settings.save(s)
            self.assertEqual(self.kometa([self.lib]), ({"added": ["Sonarr"]}, 1, 2), change)

    def test_the_import_asks_no_odd_address(self):
        """With a name and password in it, even looking the server up would give them away."""
        for url in ("http://name:secret@192.0.2.10:8989", "192.0.2.10:8989"):
            radarr = f"radarr:\n  url: http://192.0.2.10:7878\n  token: {KEY}\n"
            got, keys, n = self.kometa([self.qroot], url, radarr)
            self.assertEqual((got, keys, n, self.asked), ({"unusable": ["Sonarr"], "added": ["Radarr"]}, 1, 2, 1), url)
            s = settings.load()
            s["connections"] = s["connections"][:1]
            settings.save(s)
        plex = f"plex:\n  url: 192.0.2.10:32400\n  token: {KEY}\n"
        self.assertEqual(self.kometa([self.lib], more=plex)[0], {"there": ["Sonarr"], "unusable": ["Plex"]})
        with mock.patch.object(credstore, "plex_token", return_value=KEY):              # (it's set up already)
            self.assertEqual(self.kometa([self.lib], more=plex)[0], {"there": ["Sonarr"]})

    def test_a_file_that_isnt_a_config(self):
        cfg = os.path.join(self.home, "config.yml")
        with open(cfg, "wb") as f:
            f.write(b"sonarr:\n  url: \xff\xfe\x00")
        with mock.patch.object(self.pc.QFileDialog, "getOpenFileName", return_value=(cfg, "")), \
                mock.patch.object(self.pc, "error") as told:
            self.assertIsNone(self.pc.import_kometa_dialog(None))
        self.assertIn("Couldn't read that file", told.call_args[0][2])

    def test_the_import_says_why(self):
        for got, words in (({"added": ["Radarr"], "there": ["Sonarr"]}, ("Imported: Radarr", "Sonarr wasn't added", "Add Sonarr")),
                           ({"unusable": ["Radarr"]}, ("Radarr wasn't added", "address")), ({}, ("Nothing new found",))):
            got = {"added": [], "there": [], "unusable": [], **got}
            with mock.patch.object(self.pc.QFileDialog, "getOpenFileName", return_value=("config.yml", "")), \
                    mock.patch.object(self.pc, "import_kometa_file", return_value=got), \
                    mock.patch.object(self.pc, "info") as told:
                self.assertEqual(self.pc.import_kometa_dialog(None), got["added"])
            for w in words:
                self.assertIn(w, told.call_args[0][2])


if __name__ == "__main__":
    unittest.main()

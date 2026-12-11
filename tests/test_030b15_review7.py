"""0.3.0-beta.15, fifth review round (Codex parts A, B and C; an independent Claude reviewer for part A too).

Ready to delete holds and checks the replacement through the deletion; Sonarr/Radarr must name exactly the
items asked for before anything changes there; only the exact file FrameMedic moved is moved back or adopted
from quarantine; junk is moved only as it was listed, and its note never replaces one; the portable update's
backup is removed only if it's the very file set aside; a failing drive survives malformed details; Setup's
own files have FrameMedic's own names; tools are programs, never command scripts; an arrival is a file in
your library; requests are named by the caller's own word; connection health keeps no address; folders and
release names from servers are screened against every saved key; imported history gets fixed text."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, credstore, engine, health, proc, settings, smart, store, updater  # noqa: E402
from framemedic.util import key_of  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _Home(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15r7-")
        self.con = store.connect()

    def tearDown(self):
        self.con.close()
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def _file(self, name="f.mkv", data=b"x" * 100):
        p = os.path.join(tempfile.mkdtemp(prefix="fm-b15r7-f-"), name)
        with open(p, "wb") as fh:
            fh.write(data)
        return p


class TestReadyToDelete(_Home):
    def test_the_replacement_is_checked_again_through_the_deletion(self):
        q = self._file("in quarantine.mkv")
        new = self._file("new.mkv")
        cur = self.con.execute("INSERT INTO actions(pkey, path, quarantine_path, status, new_path, created, updated, "
                               "item_ids, item_key, delete_requested) VALUES(?,?,?,?,?,?,?,?,?,?)",
                               ("k", r"D:\TV\old.mkv", q, "verified", new, 1, 1, "[5]", "c1:5", 1))
        self.con.commit()
        ctx = mock.Mock(cfg={})
        # Sonarr/Radarr confirms, then the replacement is gone at the moment of deleting
        with mock.patch.object(engine, "deletion_risk", return_value=""), \
                mock.patch.object(engine, "_replacement_still_fine", return_value=(False, "gone")), \
                mock.patch.object(engine, "prune_quarantine_dirs"):
            out = engine.delete_requested(self.con, ctx)
        self.assertEqual(out["kept"], [cur.lastrowid])
        self.assertTrue(os.path.exists(q))                          # the original stays in quarantine


class TestExactItemsInSonarrRadarr(unittest.TestCase):
    def _arr(self, kind, record, items):
        arr = mock.Mock(spec=["file_record", "name", "kind", "call", "to_local"])
        arr.name, arr.kind = kind.capitalize(), kind
        arr.file_record.return_value = record
        arr.to_local.side_effect = lambda p: p
        arr.call.side_effect = lambda method, path, *a, **kw: items[path]
        return arr

    def test_an_episode_answer_must_be_the_episode_asked_for(self):
        m = {"file_id": 3, "parent_id": 1, "item_ids": [9]}
        f = {"path": r"D:\TV\x.mkv", "size": 5}
        rec = {"id": 3, "seriesId": 1, "path": r"D:\TV\x.mkv", "size": 5}
        arr = self._arr("sonarr", rec, {"/episode": [{"id": 9, "seriesId": 1, "episodeFileId": 3}],
                                        "/episode/9": {"id": 5, "seriesId": 1, "episodeFileId": 3}})
        self.assertIn("changed", engine._arr_changed(arr, m, f))

    def test_the_movie_must_still_own_exactly_this_file(self):
        m = {"file_id": 3, "parent_id": 1, "item_ids": [1]}
        f = {"path": r"D:\Films\x.mkv", "size": 5}
        rec = {"id": 3, "path": r"D:\Films\x.mkv", "size": 5}               # no movieId in the file record
        arr = self._arr("radarr", rec, {"/movie/1": {"id": 1, "hasFile": True, "movieFile": {"id": 4}}})
        self.assertIn("changed", engine._arr_changed(arr, m, f))
        radarr = clients.Arr("radarr", "http://127.0.0.1:7878", "k" * 32)
        movies = [{"id": 1, "path": r"D:\Films\A", "monitored": True,
                   "movieFile": {"id": 4, "movieId": 2, "path": r"D:\Films\A\a.mkv", "size": 5}}]
        with mock.patch.object(radarr, "movies", return_value=movies):
            self.assertIsNone(radarr.match(r"D:\Films\A\a.mkv"))      # a file the answer gives another movie


class TestOnlyTheFileThatWasMoved(_Home):
    def test_a_different_file_in_quarantine_is_never_moved_back(self):
        orig = os.path.join(tempfile.mkdtemp(prefix="fm-b15r7-o-"), "orig.mkv")
        q = self._file("q.mkv", b"someone else's file")
        cur = self.con.execute("INSERT INTO actions(pkey, path, quarantine_path, status, created, updated, stage, "
                               "quarantine_qid) VALUES(?,?,?,?,?,?,?,?)",
                               ("k", orig, q, "in_progress", 1, 1, "quarantined", "the moved file's fingerprint"))
        a = self.con.execute("SELECT * FROM actions WHERE id=?", (cur.lastrowid,)).fetchone()
        self.assertEqual(engine._put_back(self.con, a, "x"), "kept")
        self.assertTrue(os.path.exists(q) and not os.path.exists(orig))

    def test_junk_moves_only_as_listed_and_never_replaces_a_note(self):
        p = self._file("leftover.part")
        with self.assertRaises(OSError):
            engine.quarantine_junk({}, p, None)
        cfg = {"replace": {"quarantine_location": "folder", "quarantine_folder": tempfile.mkdtemp(prefix="fm-b15r7-q-"),
                           "quarantine_dirname": "FrameMedic-quarantine"}}
        st = os.stat(p)
        with mock.patch.object(engine, "unique_path", side_effect=lambda x: x), \
                mock.patch.object(engine, "mark_quarantine_dir"):
            target = engine.quarantine_path_for(cfg, p, os.path.join("junk", __import__("datetime").date.today().isoformat()))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target + ".json", "w") as fh:
                fh.write("a note that was already there")
            engine.quarantine_junk(cfg, p, (st.st_size, st.st_mtime))
        with open(target + ".json") as fh:
            self.assertEqual(fh.read(), "a note that was already there")


class TestPortableBackupCleanUp(_Home):
    def test_only_the_very_file_set_aside_is_removed(self):
        target = self._file("FrameMedic.exe", b"new version")
        keep = self._file("FrameMedic.old.exe", b"old version")
        gone = self._file("FrameMedic.old-2.exe", b"old version")
        sha_new, sha_old = updater._sha256_of(target), updater._sha256_of(keep)
        updater._save_state(backups=[
            {"path": keep, "for": target, "sha": sha_new, "old_sha": sha_old, "ident": [0, 0, 0, 0]},   # yours now
            {"path": gone, "for": target, "sha": sha_new, "old_sha": sha_old, "ident": list(updater._identity(gone))}])
        with mock.patch.object(updater, "current_exe", return_value=None):
            updater.cleanup_after_update()
        self.assertTrue(os.path.exists(keep))
        self.assertFalse(os.path.exists(gone))


class TestDriveFailuresSurvive(_Home):
    def test_windows_failures_survive_malformed_details(self):
        disks = [{"DeviceId": 1, "SerialNumber": "S1", "HealthStatus": "Unhealthy"},
                 {"DeviceId": 2, "SerialNumber": "S2", "HealthStatus": "Healthy", "OperationalStatus": ["Predictive Failure"]}]
        rel = [{"DeviceId": 1, "Temperature": "hot", "PowerOnHours": "many"}]
        with mock.patch.object(smart, "_ps_json", side_effect=[disks, rel]):
            got = smart._windows_disks()
        self.assertEqual([d["status"] for d in got], ["failing", "failing"])
        smart.record(self.con, got + [{"disk": "x", "status": "failing", "power_on_hours": "lots", "size": "big"}])
        self.assertEqual(sum(d["status"] == "failing" for d in smart.latest(self.con)), 3)

    def test_a_malformed_device_entry_loses_nothing_else(self):
        def run_tool(args, *a, **k):
            if "--scan-open" in args:
                return 0, '{"devices": ["not a device", {"name": "/dev/sda"}]}', "", False
            return 0, '{"serial_number": "S1", "smart_status": {"passed": false}, "temperature": "hot"}', "", False
        with mock.patch.object(smart, "run_tool", side_effect=run_tool):
            self.assertEqual([d["status"] for d in smart._smartctl_disks("C:\\smartctl.exe")], ["failing"])


class TestSetupAndTools(unittest.TestCase):
    def test_setup_installs_only_the_app(self):
        iss = open(os.path.join(ROOT, "installer", "FrameMedic.iss"), encoding="utf-8").read()
        files = iss[iss.index("[Files]"):iss.index("[Icons]")]
        self.assertEqual([ln for ln in files.splitlines() if ln.startswith("Source:")],
                         ['Source: "..\\dist\\FrameMedic.exe"; DestDir: "{app}"; Flags: ignoreversion'])

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_a_tool_is_a_program_never_a_command_script(self):
        d = tempfile.mkdtemp(prefix="fm-b15r7-t-")
        cmd = os.path.join(d, "ffprobe.cmd")
        open(cmd, "w").close()
        with self.assertRaises(FileNotFoundError):
            proc.run_tool([cmd, "-version"], 5)
        self.assertEqual(proc.resolve_configured("ffprobe", cmd), "")
        self.assertIn("isn't a program", proc.tool_report({"ffprobe": cmd}, check_versions=False)["ffprobe"]["custom_problem"])


class TestWhatsWrittenOut(_Home):
    def test_an_arrival_is_a_file_in_your_library(self):
        lib = tempfile.mkdtemp(prefix="fm-b15r7-lib-")
        inside = os.path.join(lib, "Show", "a.mkv")
        os.makedirs(os.path.dirname(inside))
        open(inside, "wb").close()
        ctx = mock.Mock(cfg={"general": {"roots": {lib: "c1"}}})
        self.assertTrue(engine._in_library(ctx, inside))
        self.assertFalse(engine._in_library(ctx, os.path.join(lib, "Show", "missing.mkv")))
        self.assertFalse(engine._in_library(ctx, self._file()))      # a real file, outside your library folders
        self.assertFalse(engine._in_library(ctx, "abcdefghijklmnop0123.mkv"))

    def test_requests_are_named_by_the_callers_word(self):
        arr = clients.Arr("sonarr", "https://proxy.example/MoViE", "k" * 32)
        with mock.patch.object(clients, "http_json", return_value={}) as h:
            arr.call("GET", "/episode/12")
        self.assertEqual(h.call_args.kwargs["op"], "episode")

    def test_connection_health_keeps_no_address(self):
        url = "https://proxy.example/?accessKey=SeCrEtAcCeSs"
        conn = {"id": "c1", "kind": "sonarr", "url": url, "name": "Sonarr"}
        with mock.patch.object(credstore, "connection_key_for", return_value=("k" * 32, "ok")), \
                mock.patch.object(clients.Arr, "status", side_effect=clients.ApiError("GET system -> HTTP 404 Not Found", 404)):
            res = health.check_connection(conn)
        self.assertNotIn("url", res)
        self.assertNotIn("SeCrEtAcCeSs", json.dumps(res))
        self.assertEqual(res["url_id"], health.url_id(url))

    def test_server_folders_and_release_names_are_screened_against_every_saved_key(self):
        arr = clients.Arr("sonarr", "http://127.0.0.1:8989", "k" * 32)
        reply = [{"path": r"D:\TV"}, {"path": "SeCrEtToKeN0123456789"}, {"path": r"D:\SeCrEtToKeN0123456789"}]
        with mock.patch.object(arr, "call", return_value=reply), \
                mock.patch.object(clients, "shares_saved_key", side_effect=lambda t, *a: "SeCrEt" in t):
            self.assertEqual(arr.root_folders(), [{"path": r"D:\TV"}])

    def test_a_saved_key_of_another_service_is_recognised(self):
        s = settings.load()
        c = settings.new_connection("radarr", "Radarr", "http://127.0.0.1:7878")
        s["connections"] = [c]
        settings.save(s)
        key = "0123456789abcdef0123456789abcdef"
        credstore.set_connection_key(c["id"], key, c["url"])
        self.assertTrue(clients.shares_saved_key("/srv/" + key[:20] + "/tv"))
        self.assertFalse(clients.shares_saved_key("/srv/media/tv"))

    def test_imported_history_gets_fixed_text_and_your_own_file_names(self):
        other = os.path.join(tempfile.mkdtemp(prefix="fm-b15r7-imp-"), "other.db")
        o = store.connect(other)
        o.execute("INSERT INTO actions(pkey, path, label, note, status, created, updated) VALUES(?,?,?,?,?,?,?)",
                  ("k", r"D:\TV\Show\Show - S01E02.mkv", "a server's title", "a server's text", "held", 1, 1))
        o.commit()
        o.close()
        store.import_database(self.con, other)
        r = self.con.execute("SELECT label, note FROM actions").fetchone()
        self.assertEqual(r["label"], "Show - S01E02")
        self.assertEqual(r["note"], "imported from another database: check it before anything happens")


if __name__ == "__main__":
    unittest.main()

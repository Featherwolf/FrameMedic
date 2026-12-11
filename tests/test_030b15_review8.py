"""0.3.0-beta.15, sixth review round (Codex parts A, B and C).

The path a held file is read through must open that file; Ready to delete keeps the original unless the very
replacement Sonarr/Radarr confirmed is still there; Radarr must name a movie-file record of that movie; the
last checks come after blocklisting; a move across drives copies and deletes exactly the file it holds; a
backup is removed only through a handle that's that file; the swap renames the bytes it verified; a failure a
drive reports always reaches the brake; server text is screened against saved addresses' sign-in parts too;
connection checks use fixed names; a release name with a password isn't shown; old notes are replaced."""
import errno
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, credstore, engine, health, settings, smart, store, updater, winfile  # noqa: E402
from framemedic.util import key_of  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402


def _file(name="f.mkv", data=b"x" * 100):
    p = os.path.join(tempfile.mkdtemp(prefix="fm-b15r8-"), name)
    with open(p, "wb") as fh:
        fh.write(data)
    return p


@unittest.skipUnless(os.name == "nt", "Windows holds")
class TestTheHeldFileItself(unittest.TestCase):
    def test_a_path_that_opens_another_file_is_never_used(self):
        a, b = _file("a.mkv", b"the held file"), _file("b.mkv", b"another file")
        h = engine._hold_unchanged(a)
        try:
            with mock.patch.object(engine, "_held_path", return_value=b):     # "Cut." read as "Cut"
                self.assertIsNone(engine._bound_path(h, a))
            self.assertEqual(os.path.normcase(engine._bound_path(h, a)), os.path.normcase(os.path.realpath(a)))
        finally:
            engine._release(h)


class TestReadyToDelete(_Rules):
    def _requested(self, status="superseded"):
        q = _file("in quarantine.mkv")
        cur = self.con.execute("INSERT INTO actions(pkey, path, quarantine_path, status, created, updated, item_ids, "
                               "item_key, delete_requested) VALUES(?,?,?,?,?,?,?,?,?)",
                               ("k", r"D:\TV\old.mkv", q, status, 1, 1, "[5]", "c1:5", 1))
        self.con.commit()
        return cur.lastrowid, q

    def test_the_confirmed_replacement_gone_keeps_the_original(self):
        aid, q = self._requested()
        gone = self.con.execute("INSERT INTO actions(pkey, path, status, new_path, created, updated, item_key) "
                                "VALUES(?,?,?,?,?,?,?)", ("k2", r"D:\TV\x.mkv", "verified",
                                                         os.path.join(tempfile.mkdtemp(), "gone.mkv"), 1, 1, "c1:5"))

        def confirmed(con, a, ctx, out):
            out["good"] = gone.lastrowid               # Sonarr/Radarr confirmed this one, which then disappears
            return ""
        with mock.patch.object(engine, "deletion_risk", side_effect=confirmed), \
                mock.patch.object(engine, "prune_quarantine_dirs"):
            out = engine.delete_requested(self.con, self.ctx)
        self.assertEqual(out["kept"], [aid])
        self.assertTrue(os.path.exists(q))

    def test_no_confirmed_replacement_keeps_the_original(self):
        aid, q = self._requested()
        with mock.patch.object(engine, "deletion_risk", return_value=""), \
                mock.patch.object(engine, "prune_quarantine_dirs"):
            out = engine.delete_requested(self.con, self.ctx)
        self.assertEqual(out["kept"], [aid])
        self.assertTrue(os.path.exists(q))


class TestRadarrFileRecord(unittest.TestCase):
    def _radarr(self, replies):
        arr = clients.Arr("radarr", "http://127.0.0.1:7878", "k" * 32)
        return arr, mock.patch.object(arr, "call", side_effect=lambda method, path, *a, **k: replies.get(path))

    def test_an_arrival_needs_a_movie_file_record_of_that_movie(self):
        movie = {"id": 1, "hasFile": True, "path": r"D:\Films\A", "movieFile": {"path": r"D:\Films\A\a.mkv"}}
        arr, p = self._radarr({"/movie/1": movie})
        with p:
            self.assertIsNone(arr.current_file(1, [1]))                  # no file ID
        movie["movieFile"] = {"id": 4, "path": r"D:\Films\A\a.mkv"}
        arr, p = self._radarr({"/movie/1": movie, "/moviefile/4": {"id": 4, "movieId": 2, "path": r"D:\Films\A\a.mkv"}})
        with p:
            self.assertIsNone(arr.current_file(1, [1]))                  # the record is another movie's
        arr, p = self._radarr({"/movie/1": movie, "/moviefile/4": {"id": 4, "movieId": 1, "path": r"D:\Films\A\a.mkv"}})
        with p:
            self.assertEqual(arr.current_file(1, [1]), r"D:\Films\A\a.mkv")


class TestLastChecksAfterBlocklisting(_Rules):
    def test_a_file_arriving_during_blocklisting_is_never_deleted(self):
        self.confirm(CORRUPT)
        f = dict(self.con.execute("SELECT * FROM files WHERE pkey=?", (key_of(self.files[0]),)).fetchone())
        m = self.arr.match(self.files[0])

        def blocklist(*a):
            with open(f["path"], "wb") as fh:              # a good import lands meanwhile
                fh.write(b"good import")
            return "blocklisted"
        self.arr.blocklist_release_of = blocklist
        self.arr.find_grab = lambda *a: "legacy"
        out = engine.replace_one(self.con, self.ctx, self.arr, f, m, "c1", "x", "c1:100", 1, "2026-12-11",
                                 checked_qid=engine.quick_id(f["path"]))
        self.assertEqual(out["outcome"], "skipped")
        self.assertEqual([w for w in self.arr.writes if w[0] == "delete"], [])
        self.assertEqual(open(f["path"], "rb").read(), b"good import")


class TestJunkExactlyAsListed(unittest.TestCase):
    def test_a_time_off_by_half_a_second_is_another_file(self):
        p = _file("x.part")
        st = os.stat(p)
        with self.assertRaises(OSError):
            engine.quarantine_junk({}, p, (st.st_size, st.st_mtime - 0.5))


class TestPortableUpdate(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-b15r8-h-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def test_a_backup_name_someone_else_filled_is_left_alone(self):
        folder = tempfile.mkdtemp(prefix="fm-b15r8-p-")
        cur, new = os.path.join(folder, "FrameMedic.exe"), os.path.join(folder, "download.exe")
        for p, data in ((cur, b"old version"), (new, b"new version")):
            with open(p, "wb") as fh:
                fh.write(data)
        real = updater._hardlink

        def link_then_user_replaces(a, b):
            ok = real(a, b)
            with open(b + ".mine", "wb") as fh:
                fh.write(b"my own copy")
            os.replace(b + ".mine", b)                   # the user puts their own file at the backup name
            return ok
        ver = mock.patch.object(updater, "_installed_version",
                                side_effect=lambda p: updater.__version__ if p == cur else "99.9.9")
        with mock.patch.object(updater, "ensure_verified"), ver, mock.patch.object(updater, "_exe_kind", return_value="app"), \
                mock.patch.object(updater, "_hardlink", link_then_user_replaces):
            with self.assertRaises(updater.UpdateError):
                updater.apply(new, cur, expected_sha=updater._sha256_of(cur))
        olds = [n for n in os.listdir(folder) if ".old" in n]
        self.assertTrue(olds)
        with open(os.path.join(folder, olds[0]), "rb") as fh:
            self.assertEqual(fh.read(), b"my own copy")

    @unittest.skipUnless(os.name == "nt", "Windows")
    def test_the_swap_renames_only_the_verified_bytes(self):
        folder = tempfile.mkdtemp(prefix="fm-b15r8-s-")
        staged, dest = os.path.join(folder, "staged.exe"), os.path.join(folder, "FrameMedic.exe")
        for p, data in ((staged, b"swapped in after the check"), (dest, b"old version")):
            with open(p, "wb") as fh:
                fh.write(data)
        with self.assertRaises(OSError):
            updater._atomic_replace(staged, dest, expect_sha=updater._sha256_of(dest))   # not what was verified
        with open(dest, "rb") as fh:
            self.assertEqual(fh.read(), b"old version")


class TestDriveFailuresReachTheBrake(_Rules):
    def test_a_failure_with_an_access_message_is_kept(self):
        def run_tool(args, *a, **k):
            if "--scan-open" in args:
                return 0, '{"devices": [{"name": "/dev/sda"}]}', "", False
            return 0, ('{"serial_number": "S1", "smart_status": {"passed": false}, '
                       '"smartctl": {"messages": [{"string": "Read SMART log failed: access denied"}]}}'), "", False
        with mock.patch.object(smart, "run_tool", side_effect=run_tool):
            self.assertEqual([d["status"] for d in smart._smartctl_disks("C:\\smartctl.exe")], ["failing"])

    def test_a_fresh_failure_brakes_even_if_saving_it_failed(self):
        self.confirm(CORRUPT)
        self.ctx.cfg["smart"]["enabled"] = True              # (the test set-up switches drive health off)
        self.ctx.fresh_disks = [{"disk": "Disk 1", "model": "M", "status": "failing"}]
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "braked")
        self.assertEqual(self.arr.writes, [])


class TestWhatsWrittenOut(_Rules):
    def test_an_arrival_is_recorded_by_its_canonical_path(self):
        target = self.files[1]
        roundabout = os.path.join(os.path.dirname(target), "..", os.path.basename(os.path.dirname(target)),
                                  os.path.basename(target))
        cur = self.con.execute("INSERT INTO actions(pkey, path, service, parent_id, item_ids, status, created, updated) "
                               "VALUES(?,?,?,?,?,?,?,?)", ("k", r"D:\old.mkv", "c1", 1, "[5]", "pending", 1, 1))
        self.con.commit()
        self.arr.current_file = lambda *a: roundabout
        engine.follow_up_actions(self.con, self.ctx, purge=False)
        got = self.con.execute("SELECT status, new_path FROM actions WHERE id=?", (cur.lastrowid,)).fetchone()
        self.assertEqual(got["status"], "replaced")
        self.assertNotIn("..", got["new_path"])
        self.assertEqual(key_of(got["new_path"]), key_of(target))

    def test_a_saved_addresss_sign_in_part_counts_as_a_key(self):
        s = settings.load()
        s["connections"][0]["url"] = "https://proxy.example/Ab12Cd34Ef56Gh78/sonarr"
        settings.save(s)
        self.assertTrue(clients.shares_saved_key("/data/Ab12Cd34Ef56Gh78/tv"))
        self.assertFalse(clients.shares_saved_key("/data/media/tv"))
        with mock.patch.object(credstore, "get_secret", side_effect=credstore.VaultError("denied")):
            self.assertTrue(clients.shares_saved_key("/data/media/tv"))   # can't tell: treated as shared

    def test_connection_checks_use_fixed_names(self):
        conn = {"id": "c1", "kind": "radarr", "url": "http://127.0.0.1:7878", "name": "Radarr"}
        with mock.patch.object(credstore, "connection_key_for", return_value=("k" * 32, "ok")), \
                mock.patch.object(clients.Arr, "status", return_value={"appName": "Plex-tok3n-value-here"}):
            res = health.check_connection(conn)
        self.assertEqual(res["problem"], "that address isn't Radarr")

    def test_a_release_name_with_a_password_isnt_shown(self):
        self.assertEqual(clients.release_title("Sample.Release.password=LocalProxyPass"), "")
        self.assertEqual(clients.release_title("Show.S01E01.1080p.WEB-GRP"), "Show.S01E01.1080p.WEB-GRP")

    def test_old_notes_quoting_a_release_name_are_replaced(self):
        self.con.execute("INSERT INTO actions(pkey, path, note, status, created, updated) VALUES(?,?,?,?,?,?)",
                         ("k", r"D:\x.mkv", "replaced; blocklisted release: Some.Title.password=x", "purged", 1, 1))
        self.con.execute("PRAGMA user_version=14")
        self.con.commit()
        self.con.close()
        self.con = store.connect()
        note = self.con.execute("SELECT note FROM actions WHERE pkey='k'").fetchone()[0]
        self.assertNotIn("Some.Title", note)



_FAKE_VERIFIED = None


def setUpModule():
    """Hand-made download stand-ins count as checked as they are."""
    global _FAKE_VERIFIED
    _FAKE_VERIFIED = _testenv.checked_downloads()
    _FAKE_VERIFIED.start()


def tearDownModule():
    _FAKE_VERIFIED.stop()


if __name__ == "__main__":
    unittest.main()

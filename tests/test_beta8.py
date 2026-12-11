"""0.2.0-beta.8: the focused check's remaining blockers."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from framemedic import engine, paths, updater  # noqa: E402
from framemedic.util import key_of, quick_id  # noqa: E402
from test_replace_rules import CORRUPT, _Rules  # noqa: E402


class TestPurgeOrder(_Rules):
    def test_a_replacement_that_vanishes_during_the_service_call_stops_the_delete(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        st = os.stat(new)
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',9,'ok')", (key_of(new), new, self.lib, st.st_size, st.st_mtime))
        self.con.execute("UPDATE actions SET status='verified', new_path=?, verified_at=?, verified_size=?, "
                         "verified_mtime=?, verified_qid=?", (new, time.time() - 60 * 86400, st.st_size, st.st_mtime,
                                                              quick_id(new)))
        self.con.commit()

        def vanish(pid, ids):
            os.remove(new)                         # an import removes it while the request is in flight
            return new                             # ...and the service still answers with the old path
        self.arr.current_file = vanish
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))


class TestRollbackNeverDeletes(_Rules):
    def test_both_copies_kept(self):
        q = os.path.join(tempfile.mkdtemp(), "x.mkv")
        orig = self.files[0]
        with open(q, "wb") as fh, open(orig, "rb") as src:
            fh.write(src.read())                      # an exact copy
        st = os.stat(orig)
        os.utime(q, (st.st_atime, st.st_mtime))
        r = engine._put_back(self.con, {"quarantine_path": q, "path": orig, "id": 0, "stage": "quarantining"}, "x")
        self.assertEqual(r, "kept")
        self.assertTrue(os.path.exists(q) and os.path.exists(orig))


class TestBrakeAside(unittest.TestCase):
    def test_a_brake_written_during_release_survives(self):
        home = tempfile.mkdtemp(prefix="fm-brk2-")
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}):
            with open(paths.brake_file(), "w", encoding="utf-8") as fh:
                fh.write("old brake\nsignature: a\n")
            shown = engine.brake_text()
            real = engine._write_accepted
            import threading
            scans = []

            def meanwhile(data):
                # a scan sets a new brake right now: it waits for the release to finish, then writes
                t = threading.Thread(target=engine.set_brake, args=("new brake\nsignature: b\n",))
                t.start()
                scans.append(t)
                real(data)
            with mock.patch.object(engine, "_write_accepted", meanwhile):
                self.assertTrue(engine.release_brake(reviewed=shown))
            scans[0].join(20)
            self.assertIn("new brake", engine.brake_text())

    def test_an_interrupted_release_never_hides_the_brake(self):
        home = tempfile.mkdtemp(prefix="fm-brk3-")
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}):
            engine.set_brake("a brake\nsignature: a\n")
            with mock.patch.object(engine, "_write_accepted", side_effect=OSError("disk full")):
                self.assertFalse(engine.release_brake(reviewed=engine.brake_text()))
            self.assertIn("a brake", engine.brake_text())         # still on, never renamed away


class TestImportedRestore(_Rules):
    def test_imported_items_restore_to_a_side_name(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.con.execute("UPDATE actions SET status='needs_attention', imported=1")
        self.con.commit()
        self.arr.rescan = lambda pid: None
        with self.assertRaises(ValueError) as cm:         # restored by hand: FrameMedic can't vouch for that file
            engine.restore_action(self.con, self.ctx, a["id"])
        self.assertIn("by hand", str(cm.exception))
        self.assertTrue(os.path.exists(a["quarantine_path"]))


class TestSidecars(unittest.TestCase):
    def test_only_the_exact_note_framemedic_wrote(self):
        import hashlib
        q = os.path.join(tempfile.mkdtemp(), "x.mkv")
        with open(q + ".json", "w", encoding="utf-8") as fh:
            json.dump({"original_path": r"D:\TV\x.mkv", "reason": "my own notes", "quarantined": True}, fh)
        engine._remove_sidecar(q, {"note_hash": "something else"})       # not the note FrameMedic recorded
        self.assertTrue(os.path.exists(q + ".json"))
        engine._remove_sidecar(q, {"note_hash": None})                   # an older note: left in place
        self.assertTrue(os.path.exists(q + ".json"))
        with open(q + ".json", "rb") as fh:
            h = hashlib.sha256(fh.read()).hexdigest()
        engine._remove_sidecar(q, {"note_hash": h})
        self.assertFalse(os.path.exists(q + ".json"))


class TestMixedUpdateFolders(unittest.TestCase):
    def test_a_folder_with_anything_else_in_it_is_left_alone(self):
        home = tempfile.mkdtemp(prefix="fm-upd2-")
        d = os.path.join(home, "updates", "update-backup")
        os.makedirs(d)
        for n in ("FrameMedic-Setup-0.2.0.exe", "notes.txt"):
            open(os.path.join(d, n), "w").close()
        old = time.time() - 7200
        os.utime(d, (old, old))
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}), \
                mock.patch.object(updater, "current_exe", return_value=None):
            updater.cleanup_after_update()
        self.assertEqual(sorted(os.listdir(d)), ["FrameMedic-Setup-0.2.0.exe", "notes.txt"])


if __name__ == "__main__":
    unittest.main()


class TestImportedEvidence(_Rules):
    def test_a_purged_row_never_authorizes_deleting_a_superseded_original(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        new = a["path"].replace(".mkv", " new.mkv")
        with open(new, "wb") as fh:
            fh.write(b"y" * 2000)
        st = os.stat(new)
        self.con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_at, verdict) "
                         "VALUES(?,?,?,?,?,'ok','ok',9,'ok')", (key_of(new), new, self.lib, st.st_size, st.st_mtime))
        self.con.execute("UPDATE actions SET status='superseded', item_key='c1:100'")
        self.con.execute("INSERT INTO actions(pkey, path, item_key, status, new_path, verified_at, verified_size, "
                         "verified_mtime, verified_qid, service, item_ids, created, updated) "
                         "VALUES('z', 'z', 'c1:100', 'purged', ?, ?, ?, ?, ?, 'c1', '[100]', 0, 0)",
                         (new, time.time() - 60 * 86400, st.st_size, st.st_mtime, quick_id(new)))
        self.con.commit()
        self.arr.listed = new
        engine.follow_up_actions(self.con, self.ctx)
        self.assertTrue(os.path.exists(a["quarantine_path"]))

    def test_imported_items_always_need_your_go_ahead(self):
        self.confirm(CORRUPT)
        self.plan()
        self.con.execute("UPDATE actions SET imported=1")
        self.con.commit()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        self.assertIn("imported", engine.deletion_risk(self.con, a))


class TestRestoreNote(_Rules):
    def test_restore_leaves_a_foreign_note(self):
        self.confirm(CORRUPT)
        self.plan()
        a = self.con.execute("SELECT * FROM actions").fetchone()
        with open(a["quarantine_path"] + ".json", "w", encoding="utf-8") as fh:
            json.dump({"something": "else"}, fh)
        self.arr.rescan = lambda pid: None
        engine.restore_action(self.con, self.ctx, a["id"])
        self.assertTrue(os.path.exists(a["quarantine_path"] + ".json"))


class TestBrakeNeverDropped(unittest.TestCase):
    def test_written_even_without_the_lock(self):
        home = tempfile.mkdtemp(prefix="fm-brk4-")
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}), \
                mock.patch.object(engine.BrakeLock, "__enter__", side_effect=engine.SetupError("busy")):
            engine.set_brake("a brake\n")
            self.assertIn("a brake", engine.brake_text())

    def test_a_brake_left_aside_by_beta8_is_on_again(self):
        home = tempfile.mkdtemp(prefix="fm-brk5-")
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}):
            with open(paths.brake_file() + ".releasing-1234", "w", encoding="utf-8") as fh:
                fh.write("left aside\n")
            self.assertIn("left aside", engine.brake_message())


class TestUninstallLockFiles(unittest.TestCase):
    def test_a_lock_file_with_content_isnt_ours(self):
        import types
        home = tempfile.mkdtemp(prefix="fm-unl-")
        os.makedirs(os.path.join(home, "state"))
        with open(os.path.join(home, "state", "brake.lock"), "w") as fh:
            fh.write("someone else's")
        open(os.path.join(home, "state", "run.lock"), "w").close()
        from framemedic import cli, credstore, scheduler
        with mock.patch.dict(os.environ, {"FRAMEMEDIC_HOME": home}), \
                mock.patch.object(scheduler, "status", return_value={"installed": False}), \
                mock.patch.object(credstore, "delete_secret"):
            cli.cmd_uninstall_cleanup(types.SimpleNamespace(all=True))
        self.assertTrue(os.path.exists(os.path.join(home, "state", "brake.lock")))
        self.assertFalse(os.path.exists(os.path.join(home, "state", "run.lock")))

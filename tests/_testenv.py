"""Loaded by every test module: one temporary folder per test run, under which every temporary file and folder
the tests make goes (tempfile, and TEMP/TMP for anything they start), removed when the run ends.

A run that was killed or crashed can't remove its folder, so each run also writes a record of its own
(fm-tests-run-<token>.json, with its folder, its process ID and a random token also written inside the folder).
A later run removes a recorded folder only if it still holds that token and that process has certainly ended
(Windows says there's no such process): never a folder this suite can't prove it made, and never one a run may
still be using."""
import atexit
import glob
import json
import os
import secrets
import shutil
import sys
import tempfile
import unittest

_MARKER = ".framemedic-tests"


def _alive(pid) -> bool:
    """Is that process still running? True unless it has certainly ended (so nothing is removed on a doubt)."""
    if not isinstance(pid, int) or pid <= 0:
        return True
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() != 87             # 87: no such process; anything else (denied): can't tell
    code = ctypes.c_ulong()
    ok = k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k32.CloseHandle(ctypes.c_void_p(h))
    return not ok or code.value == 259                   # STILL_ACTIVE


def _record_path(base: str, token: str) -> str:
    return os.path.join(base, f"fm-tests-run-{token}.json")


def sweep(base: str) -> None:
    """Remove the folders of earlier runs that ended without removing them (see the module text)."""
    for rec in glob.glob(os.path.join(base, "fm-tests-run-*.json")):
        try:
            with open(rec, encoding="utf-8") as f:
                r = json.load(f)
            root, token, pid = r["root"], r["token"], r["pid"]
        except (OSError, ValueError, KeyError, TypeError):
            continue                                     # not a record this can read: left alone
        if not isinstance(root, str) or not os.path.isdir(root):
            try:
                os.remove(rec)                           # its folder is gone: the record is done
            except OSError:
                pass
            continue
        if _alive(pid):
            continue                                     # still running, or can't tell
        try:
            with open(os.path.join(root, _MARKER), encoding="utf-8") as f:
                mine = bool(token) and f.read().strip() == token
        except OSError:
            mine = False
        if not mine:
            continue                                     # not provably this suite's: never deleted
        shutil.rmtree(root, ignore_errors=True)
        if not os.path.isdir(root):
            try:
                os.remove(rec)
            except OSError:
                pass


if not getattr(tempfile, "_framemedic_tests_root", None):
    _base = tempfile.gettempdir()
    sweep(_base)
    _root = tempfile.mkdtemp(prefix="fm-tests-")
    _token = secrets.token_hex(16)
    with open(os.path.join(_root, _MARKER), "w", encoding="utf-8") as _f:
        _f.write(_token)
    _rec = _record_path(_base, _token)
    with open(_rec, "x", encoding="utf-8") as _f:        # this run's own record: no other run writes it
        json.dump({"root": _root, "pid": os.getpid(), "token": _token}, _f)
    tempfile.tempdir = _root
    tempfile._framemedic_tests_root = _root
    os.environ["TEMP"] = os.environ["TMP"] = _root
    # never the real data folder: a test that sets no FRAMEMEDIC_HOME of its own (or unsets it) gets this run's
    # throwaway one, and the fallback (%LOCALAPPDATA%\FrameMedic) points inside this run's folder too
    for _name, _sub in (("FRAMEMEDIC_HOME", "home-default"), ("LOCALAPPDATA", "localappdata")):
        os.makedirs(os.path.join(_root, _sub), exist_ok=True)
        os.environ[_name] = os.path.join(_root, _sub)
    _DEFAULT_HOME = os.environ["FRAMEMEDIC_HOME"]

    def _clean():
        import gc
        import sqlite3
        for o in gc.get_objects():       # databases the tests kept open would keep their files
            if isinstance(o, sqlite3.Connection):
                try:
                    o.close()
                except Exception:
                    pass
        gc.collect()
        import logging
        logging.shutdown()               # FrameMedic's own log file, kept open until now
        shutil.rmtree(_root, ignore_errors=True)
        if not os.path.isdir(_root):
            try:
                os.remove(_rec)
            except OSError:
                pass
    atexit.register(_clean)

    def _let_jobs_end(result, stop=unittest.TestResult.stopTestRun):
        """Before a run ends: wait for the background jobs of the pages its tests made. Qt ends the whole process with
        an error when a page goes while its thread is still running."""
        import gc
        qthread = getattr(sys.modules.get("PySide6.QtCore"), "QThread", ())
        for o in gc.get_objects():
            try:
                if isinstance(o, qthread) and o.isRunning():
                    o.wait(15000)
            except RuntimeError:         # (Qt has removed it already)
                pass
        return stop(result)
    unittest.TestResult.stopTestRun = _let_jobs_end


def mark_checked_here(con, qid=None) -> None:
    """For tests: record that this PC deep-checked each file as it is now, after any replacement's arrival (what a
    real deep check records): the file's fingerprint (or qid, when the test fakes fingerprints), the time, and a
    place in the database's own order of events after every arrival."""
    from framemedic import store
    from framemedic.util import quick_id
    for r in con.execute("SELECT id FROM actions WHERE new_path IS NOT NULL AND arrival_seq IS NULL").fetchall():
        con.execute("UPDATE actions SET arrival_seq=? WHERE id=?", (store.next_seq(con), r[0]))
    for r in con.execute("SELECT pkey, path, deep_status FROM files").fetchall():
        q, seq = qid or quick_id(r[1]), store.next_seq(con)
        con.execute("UPDATE files SET local_deep_at=COALESCE(deep_at, ?), local_deep_qid=?, local_deep_seq=?, "
                    "local_deep_proof=? WHERE pkey=?",
                    (__import__("time").time(), q, seq, store.check_proof(seq, q, r[2]), r[0]))


def prove_verified(con) -> None:
    """For tests that set a replacement as verified directly: record it the way this version verifies one (an
    arrival, then a deep check of the file made here, and the proof only this version writes)."""
    from framemedic import store
    from framemedic.util import key_of, quick_id
    for a in con.execute("SELECT * FROM actions WHERE status='verified' AND new_path IS NOT NULL").fetchall():
        arrival = a["arrival_seq"] or store.next_seq(con)
        con.execute("UPDATE actions SET arrival_seq=? WHERE id=?", (arrival, a["id"]))
        f = con.execute("SELECT * FROM files WHERE pkey=?", (key_of(a["new_path"]),)).fetchone()
        if not f:
            continue
        qid = f["local_deep_qid"] or quick_id(a["new_path"])
        seq = f["local_deep_seq"] if (f["local_deep_seq"] or 0) > arrival else store.next_seq(con)
        con.execute("UPDATE files SET local_deep_qid=?, local_deep_seq=?, local_deep_proof=? WHERE pkey=?",
                    (qid, seq, store.check_proof(seq, qid, f["deep_status"]), f["pkey"]))
        con.execute("UPDATE actions SET verified_seq=?, verified_proof=? WHERE id=?",
                    (seq, store.verification_proof(a["id"], arrival, seq, qid), a["id"]))



class AutoVerified(dict):
    """A stand-in for the updater's record of checked downloads: a download a test made by hand counts as
    checked as it is (its digest now); one a test recorded explicitly keeps that record."""

    def get(self, path, default=None):
        if path in self:
            return dict.get(self, path)
        try:
            import hashlib
            with open(path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        except OSError:
            return default


def checked_downloads():
    """A patch for tests that make download stand-ins by hand (see AutoVerified)."""
    from unittest import mock
    from framemedic import updater
    return mock.patch.object(updater, "_verified", AutoVerified())

"""Loaded by every test module: one temporary folder per test run, under which every temporary file and folder
the tests make goes (tempfile, and TEMP/TMP for anything they start), removed when the run ends.

A run that was killed or crashed can't remove its folder, so each run also records its folder, with a random
token written inside it and its process ID, in fm-tests-runs.json. A later run removes a recorded folder only
if it still holds that token and its process has ended: never a folder this suite can't prove it made, and
never one a run is still using."""
import atexit
import json
import os
import secrets
import shutil
import tempfile

_REGISTRY = "fm-tests-runs.json"
_MARKER = ".framemedic-tests"


def _alive(pid) -> bool:
    """Is that process still running? (True when it can't be told, so nothing is removed.)"""
    if not isinstance(pid, int) or pid <= 0:
        return True
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    import ctypes
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False                                     # no such process
    code = ctypes.c_ulong()
    ok = k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k32.CloseHandle(ctypes.c_void_p(h))
    return not ok or code.value == 259                   # STILL_ACTIVE


def _read_runs(base: str) -> list:
    try:
        with open(os.path.join(base, _REGISTRY), encoding="utf-8") as f:
            runs = json.load(f)
        return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []
    except (OSError, ValueError):
        return []


def _write_runs(base: str, runs: list) -> None:
    path = os.path.join(base, _REGISTRY)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(runs, f)
        os.replace(tmp, path)
    except OSError:
        pass


def sweep(base: str) -> None:
    """Remove the folders of earlier runs that ended without removing them (see the module text)."""
    keep = []
    for r in _read_runs(base):
        root, token = r.get("root"), r.get("token")
        if not isinstance(root, str) or not os.path.isdir(root):
            continue                                     # already gone
        if _alive(r.get("pid")):
            keep.append(r)                               # still running (or can't tell)
            continue
        try:
            with open(os.path.join(root, _MARKER), encoding="utf-8") as f:
                mine = bool(token) and f.read().strip() == token
        except OSError:
            mine = False
        if not mine:
            continue                                     # not provably this suite's: forget it, never delete it
        shutil.rmtree(root, ignore_errors=True)
        if os.path.isdir(root):
            keep.append(r)                               # something still held a file: next time
    _write_runs(base, keep)


if not getattr(tempfile, "_framemedic_tests_root", None):
    _base = tempfile.gettempdir()
    sweep(_base)
    _root = tempfile.mkdtemp(prefix="fm-tests-")
    _token = secrets.token_hex(16)
    with open(os.path.join(_root, _MARKER), "w", encoding="utf-8") as _f:
        _f.write(_token)
    _write_runs(_base, _read_runs(_base) + [{"root": _root, "pid": os.getpid(), "token": _token}])
    tempfile.tempdir = _root
    tempfile._framemedic_tests_root = _root
    os.environ["TEMP"] = os.environ["TMP"] = _root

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
            _write_runs(_base, [r for r in _read_runs(_base) if r.get("root") != _root])
    atexit.register(_clean)


def mark_checked_here(con, qid=None) -> None:
    """For tests: record that this PC deep-checked each file as it is now, after any replacement's arrival (what a
    real deep check records): the file's fingerprint (or qid, when the test fakes fingerprints), the time, and a
    place in the database's own order of events after every arrival."""
    from framemedic import store
    from framemedic.util import quick_id
    for r in con.execute("SELECT id FROM actions WHERE new_path IS NOT NULL AND arrival_seq IS NULL").fetchall():
        con.execute("UPDATE actions SET arrival_seq=? WHERE id=?", (store.next_seq(con), r[0]))
    for r in con.execute("SELECT pkey, path FROM files").fetchall():
        con.execute("UPDATE files SET local_deep_at=COALESCE(deep_at, ?), local_deep_qid=?, local_deep_seq=? "
                    "WHERE pkey=?", (__import__("time").time(), qid or quick_id(r[1]), store.next_seq(con), r[0]))

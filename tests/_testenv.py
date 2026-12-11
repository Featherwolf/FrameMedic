"""Loaded by every test module: one temporary folder per test run, under which every temporary file and folder
the tests make goes (tempfile, and TEMP/TMP for anything they start), removed when the run ends. A run's folder
left behind by a crash is removed by a later run once it's six hours old."""
import atexit
import os
import shutil
import tempfile
import time

if not getattr(tempfile, "_framemedic_tests_root", None):
    _base = tempfile.gettempdir()
    try:
        for _n in os.listdir(_base):
            _p = os.path.join(_base, _n)
            if _n.startswith("fm-tests-") and os.path.isdir(_p) and time.time() - os.path.getmtime(_p) > 6 * 3600:
                shutil.rmtree(_p, ignore_errors=True)
    except OSError:
        pass
    _root = tempfile.mkdtemp(prefix="fm-tests-")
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
    atexit.register(_clean)


def mark_checked_here(con, qid=None) -> None:
    """For tests: record that this PC deep-checked each file as it is now (what a real deep check records):
    the fingerprint of the file (or qid, when the test fakes fingerprints) and the time of its deep check."""
    from framemedic.util import quick_id
    for r in con.execute("SELECT pkey, path FROM files").fetchall():
        con.execute("UPDATE files SET local_deep_at=COALESCE(deep_at, ?), local_deep_qid=? WHERE pkey=?",
                    (__import__("time").time(), qid or quick_id(r[1]), r[0]))

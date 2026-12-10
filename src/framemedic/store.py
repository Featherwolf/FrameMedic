"""SQLite database: every file checked, every replacement made, every run."""
from __future__ import annotations

import sqlite3

from . import paths
from .util import now

SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
  pkey TEXT PRIMARY KEY, path TEXT, root TEXT, size INTEGER, mtime REAL, first_seen REAL, last_seen REAL,
  probe_at REAL, probe_status TEXT, probe_detail TEXT, duration REAL, info TEXT,
  deep_at REAL, deep_status TEXT, deep_detail TEXT, deep_errors INTEGER,
  plex_flag TEXT, user_override TEXT,
  verdict TEXT, verdict_at REAL
);
CREATE INDEX IF NOT EXISTS files_verdict ON files(verdict);
CREATE INDEX IF NOT EXISTS files_root ON files(root);
CREATE TABLE IF NOT EXISTS actions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, pkey TEXT, path TEXT, service TEXT, item_key TEXT,
  parent_id INTEGER, item_ids TEXT, file_id INTEGER, label TEXT, reason TEXT,
  quarantine_path TEXT, status TEXT, strike INTEGER, created REAL, updated REAL,
  new_path TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, started REAL, ended REAL, mode TEXT, stats TEXT
);
CREATE TABLE IF NOT EXISTS junk(
  pkey TEXT PRIMARY KEY, path TEXT, root TEXT, kind TEXT, size INTEGER, mtime REAL, first_seen REAL
);
CREATE TABLE IF NOT EXISTS drive_health(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, disk TEXT, model TEXT, serial TEXT,
  status TEXT, detail TEXT
);
"""

VERDICTS = ("ok", "pending", "suspect", "corrupt", "ignored")

# columns added after 0.1.0 (added to existing databases on open)
_MIGRATIONS = {
    "runs": [("status", "TEXT"), ("reason", "TEXT"), ("resume_at", "REAL"), ("updated", "REAL")],
    "actions": [("stage", "TEXT"), ("arrived_at", "REAL"), ("verified_at", "REAL")],
    "files": [("hash", "TEXT"), ("hash_at", "REAL"), ("hash_status", "TEXT"), ("hash_detail", "TEXT"),
              ("expected_minutes", "REAL"), ("meta_status", "TEXT"), ("meta_detail", "TEXT"),
              ("queued", "TEXT"), ("queued_at", "REAL")],
}


def connect(path: str | None = None) -> sqlite3.Connection:
    con = sqlite3.connect(path or paths.db_file(), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    for table, cols in _MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    con.commit()
    return con


def compute_verdict(r) -> str | None:
    """corrupt | suspect | ok | pending (quick check passed, deep not yet) | ignored | None (unchecked)."""
    if r["user_override"] == "ignore":
        return "ignored"
    if r["user_override"] == "replace":
        return "corrupt"
    ps, ds = r["probe_status"], r["deep_status"]
    keys = r.keys() if hasattr(r, "keys") else r
    hs = r["hash_status"] if "hash_status" in keys else None
    ms = r["meta_status"] if "meta_status" in keys else None
    if ps is None:
        return None
    if "corrupt" in (ps, ds, hs):
        return "corrupt"
    # the runtime comparison (ms) is advisory: a file shorter than expected is reported, never replaced
    if "suspect" in (ps, ds, hs) or ms in ("suspect", "corrupt") or ps == "error" or ds == "error" \
            or r["plex_flag"]:
        return "suspect"
    if ds == "ok":
        return "ok"
    return "pending"


def refresh_verdict(con, pkey: str) -> str | None:
    r = con.execute("SELECT * FROM files WHERE pkey=?", (pkey,)).fetchone()
    if not r:
        return None
    v = compute_verdict(r)
    if v != r["verdict"]:
        con.execute("UPDATE files SET verdict=?, verdict_at=? WHERE pkey=?", (v, now(), pkey))
    return v


def reset_checks(con, where: str, params=()) -> int:
    # a checksum taken earlier stays as the baseline and is compared again soon (hash_at=0), so asking for
    # a re-check never switches off silent-corruption detection for the file
    cur = con.execute(f"""UPDATE files SET probe_at=NULL, probe_status=NULL, probe_detail=NULL, deep_at=NULL,
                          deep_status=NULL, deep_detail=NULL, deep_errors=NULL,
                          hash_status=CASE WHEN hash IS NOT NULL THEN 'ok' ELSE NULL END,
                          hash_at=CASE WHEN hash IS NOT NULL THEN 0 ELSE hash_at END,
                          hash_detail=NULL, verdict=NULL WHERE {where}""",
                      params)
    con.commit()
    return cur.rowcount


def queue_recheck(con, pkeys: list[str]) -> tuple[int, int]:
    """Ask for these files to be checked again at the start of the next run. Files already waiting (or being
    checked again) are left alone, so asking twice never queues the work twice. Returns (queued, already)."""
    already = 0
    queued = 0
    for k in pkeys:
        r = con.execute("SELECT queued FROM files WHERE pkey=?", (k,)).fetchone()
        if not r:
            continue
        if r["queued"] in ("recheck", "rechecking"):
            already += 1
            continue
        con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=?", (now(), k))
        queued += 1
    con.commit()
    return queued, already


def cancel_queued(con, pkeys: list[str]) -> int:
    """Withdraw a queued re-check that hasn't started yet."""
    q = ",".join("?" * len(pkeys))
    cur = con.execute(f"UPDATE files SET queued=NULL, queued_at=NULL WHERE queued='recheck' AND pkey IN ({q})",
                      list(pkeys))
    con.commit()
    return cur.rowcount


def start_queued_rechecks(con) -> int:
    """At the start of a run: files queued for a re-check lose their old results and go first."""
    n = reset_checks(con, "queued='recheck'")
    con.execute("UPDATE files SET queued='rechecking' WHERE queued='recheck'")
    con.commit()
    return n


def finish_rechecks(con) -> int:
    """Re-checks whose checks are complete (deep check done, or the quick check already found it broken)."""
    cur = con.execute("UPDATE files SET queued=NULL, queued_at=NULL WHERE queued='rechecking' AND probe_at IS NOT "
                      "NULL AND (deep_status IS NOT NULL OR probe_status NOT IN ('ok','suspect'))")
    con.commit()
    return cur.rowcount


def set_override(con, pkey: str, value: str | None) -> str | None:
    con.execute("UPDATE files SET user_override=? WHERE pkey=?", (value, pkey))
    v = refresh_verdict(con, pkey)
    con.commit()
    return v


def import_database(con, other_path: str) -> dict:
    """Copy files/actions/runs from another database with the same layout (e.g. an earlier
    script version), keeping existing rows. Returns counts."""
    src = sqlite3.connect(other_path)
    src.row_factory = sqlite3.Row
    counts = {}
    for table, key in (("files", "pkey"), ("actions", None), ("runs", None)):
        try:
            rows = src.execute(f"SELECT * FROM {table}").fetchall()
        except sqlite3.Error:
            counts[table] = 0
            continue
        if not rows:
            counts[table] = 0
            continue
        cols = [c for c in rows[0].keys() if c != "id" or key]
        mine = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        cols = [c for c in cols if c in mine]
        ph = ",".join("?" * len(cols))
        verb = "INSERT OR IGNORE" if key else "INSERT"
        con.executemany(f"{verb} INTO {table}({','.join(cols)}) VALUES({ph})",
                        [tuple(r[c] for c in cols) for r in rows])
        counts[table] = len(rows)
    con.commit()
    src.close()
    return counts

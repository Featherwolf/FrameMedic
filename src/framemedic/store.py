"""SQLite database: every file checked, every replacement made, every run."""
from __future__ import annotations

import re
import sqlite3

from . import paths
from .util import now, key_of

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

# a corrupt file you restored from quarantine and haven't marked: never replaced automatically. For lists and counts
# (a query on files; the disk isn't read). Noted by whatever compared its fingerprint (note_restored), together with
# the check result it was found by: any later check, or another file at that path, and it no longer holds
_LAST_CHECK = "MAX(COALESCE(files.deep_at, 0), COALESCE(files.probe_at, 0))"
RESTORED_SQL = f"(files.verdict='corrupt' AND files.user_override IS NULL AND files.restored_check={_LAST_CHECK})"

VERDICTS = ("ok", "pending", "suspect", "corrupt", "ignored")

# columns added after 0.1.0 (added to existing databases on open)
_MIGRATIONS = {
    # what's known of each drive (0.4.2: drives.py), in the newest check's rows only
    "drive_health": [("state", "TEXT")],
    "runs": [("status", "TEXT"), ("reason", "TEXT"), ("resume_at", "REAL"), ("updated", "REAL"),
             ("imported", "INTEGER"),
             # "new": a short run of new downloads (0.4.0): not a scan, so never the "last scan" or in the history
             ("kind", "TEXT")],
    "actions": [("arrival_seq", "INTEGER"), ("verified_proof", "TEXT"), ("verified_seq", "INTEGER"), ("stage", "TEXT"), ("arrived_at", "REAL"), ("verified_at", "REAL"), ("delete_requested", "REAL"),
                ("verified_size", "INTEGER"), ("verified_mtime", "REAL"), ("delete_risk_ok", "INTEGER"),
                ("verified_qid", "TEXT"), ("quarantine_qid", "TEXT"), ("auto_attempt", "REAL"), ("delete_qid", "TEXT"),
                ("imported", "INTEGER"), ("note_hash", "TEXT"),
                # why it's waiting, or its original is kept (shown on the Replacements page; 0.3.1 on)
                ("wait_reason", "TEXT"), ("wait_kind", "TEXT"), ("wait_since", "REAL"),
                # items FrameMedic monitored to search that weren't before: unmonitored again once replaced (0.4.0)
                ("restore_unmonitored", "TEXT"),
                # when you asked to restore the original: it's never deleted automatically from then on (0.4.2)
                ("restore_asked", "REAL"),
                # the release group the broken file came from, when Sonarr/Radarr said (0.4.0)
                ("release_group", "TEXT")],
    "junk": [("file_id", "TEXT")],
    "files": [("hash", "TEXT"), ("hash_at", "REAL"), ("hash_status", "TEXT"), ("hash_detail", "TEXT"),
              ("expected_minutes", "REAL"), ("meta_status", "TEXT"), ("meta_detail", "TEXT"),
              ("queued", "TEXT"), ("queued_at", "REAL"),
              ("imported", "INTEGER"),           # 1: came from an imported database; a check here clears it
              ("local_deep_at", "REAL"),         # when a deep check made on this PC (0.3.0-beta.12 on) ran
              ("local_deep_qid", "TEXT"),        # the fingerprint of the exact file that check read
              ("local_deep_fid", "TEXT"),        # its volume and file ID then (a rename keeps it; 0.4.0 on)
              ("local_deep_seq", "INTEGER"),     # its place in this database's own order of events
              ("local_deep_proof", "TEXT"),      # written by the check itself (0.3.0-beta.15 on)
              ("tdarr_note", "TEXT"),            # which Tdarr flow transcoded a broken file, and when (0.4.0)
              ("changed_at", "REAL"),            # when a listing found it new or changed at its path (0.4.1)
              ("deep_bad", "TEXT"),              # where in the file the deep check found damage: [seconds] (0.4.2)
              ("hash_seen", "TEXT"),             # the other checksum found, when it changed (0.4.2)
              # why the whole file couldn't be read for its checksum, and when: tried again later (0.4.2)
              ("hash_error", "TEXT"), ("hash_error_at", "REAL"),
              # 1: what reading the whole file found stands until it's read again, whatever the settings (0.4.2)
              ("hash_again", "INTEGER"),
              ("fresh_left", "REAL"),            # when a long read of it before a scan's checks began or was cut off (0.4.2)
              ("verdict_before", "TEXT"),        # its verdict before a re-check: still corrupt isn't a new find (0.4.2)
              ("restored_check", "REAL"),        # the time of the check that found a file you restored (0.4.2)
              # which file is marked as fine (its volume and file ID, its fingerprint): a rename keeps the mark (0.4.2)
              ("mark_fid", "TEXT"), ("mark_qid", "TEXT")],
}


SCHEMA_VERSION = 17         # the last one-off repair below

# a wait reason (actions.wait_*) belongs to the status it was given in: any change of status clears it (also when an
# earlier version, after going back, changes the status)
TRIGGERS = {"actions_wait_clear": (
    "CREATE TRIGGER IF NOT EXISTS actions_wait_clear AFTER UPDATE OF status ON actions "
    "WHEN NEW.status IS NOT OLD.status AND NEW.wait_kind IS NOT NULL BEGIN "
    "UPDATE actions SET wait_kind=NULL, wait_reason=NULL, wait_since=NULL WHERE id=NEW.id; END")}


def _up_to_date(con) -> bool:
    """True when every table, index and column exists and every repair is done: opening then needs no write
    lock, so the window and background checks open while a run is saving (they used to wait for it)."""
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master")}
    if any(n not in names for n in re.findall(r"IF NOT EXISTS (\w+)", SCHEMA)):
        return False
    for table, cols in _MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if any(name not in have for name, _ in cols):
            return False
    if any(n not in names for n in TRIGGERS):
        return False
    return con.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION


def connect(path: str | None = None) -> sqlite3.Connection:
    con = sqlite3.connect(path or paths.db_file(), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    if con.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
        con.execute("PRAGMA journal_mode=WAL")
    if _up_to_date(con):
        return con
    con.executescript(SCHEMA)
    # one connection at a time decides and applies upgrades (several FrameMedic processes may open at once)
    con.execute("BEGIN IMMEDIATE")
    for table, cols in _MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    for sql in TRIGGERS.values():          # after the columns they use
        con.execute(sql)
    if con.execute("PRAGMA user_version").fetchone()[0] < 1:
        _repair_v1(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 2:
        _repair_v2(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 3:
        _repair_v3(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 4:
        con.execute("UPDATE actions SET imported=1, auto_attempt=NULL, item_key='imported:'||COALESCE(item_key,'') "
                    "WHERE stage='imported' AND imported IS NULL")
        con.execute("PRAGMA user_version=4")
    if con.execute("PRAGMA user_version").fetchone()[0] < 5:
        _repair_v5(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 6:
        _repair_v6(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 7:
        _repair_v7(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 8:
        _repair_v8(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 9:
        _repair_v9(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 10:
        _repair_v10(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 11:
        _repair_v11(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 12:
        _repair_v12(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 13:
        _repair_v13(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 14:
        _repair_v14(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 15:
        _repair_v15(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 16:
        _repair_v16(con)
    if con.execute("PRAGMA user_version").fetchone()[0] < 17:
        _repair_v17(con)
    con.commit()
    return con


def _repair_v7(con) -> None:
    """Once, after upgrading to 0.3.0: from now on a run's findings are counted by the safety brake before
    anything is replaced, unless they already were. Runs that finished before the upgrade were handled by the
    rules of their version only if they ran in Auto-replace and finished: those are marked as counted. Report-only
    runs and runs cut short stay unmarked, so what they found is counted before anything is replaced."""
    import json
    for r in con.execute("SELECT id, stats FROM runs WHERE status NOT IN ('running', 'interrupted') "
                         "AND mode='replace'").fetchall():
        try:
            st = json.loads(r[1] or "{}")
        except ValueError:
            st = {}
        if isinstance(st, dict):
            st["brake_checked"] = True
            con.execute("UPDATE runs SET stats=? WHERE id=?", (json.dumps(st, default=str), r[0]))
    con.execute("PRAGMA user_version=7")


def _repair_v8(con) -> None:
    """Once: 0.3.0-beta.7 marked Report-only runs as already counted by the safety brake, though no brake ever
    saw them. Those marks are removed, so their findings are counted before Auto-replace acts."""
    import json
    for r in con.execute("SELECT id, stats FROM runs WHERE mode != 'replace' OR mode IS NULL").fetchall():
        try:
            st = json.loads(r[1] or "{}")
        except ValueError:
            continue
        if isinstance(st, dict) and st.get("brake_checked"):
            st.pop("brake_checked")
            con.execute("UPDATE runs SET stats=? WHERE id=?", (json.dumps(st, default=str), r[0]))
    con.execute("PRAGMA user_version=8")


def _repair_v9(con) -> None:
    """Once: before 0.3.0-beta.9 an imported database's results looked like checks made here, so a
    replacement verified then may rest on one. Every replacement verified but not yet cleared goes back to
    waiting for a fresh deep check made here (its new copy is queued), and its quarantine period starts again
    from that check. Nothing is deleted or moved by this."""
    rows = con.execute("SELECT id, new_path FROM actions WHERE status='verified' AND imported IS NULL").fetchall()
    for r in rows:
        con.execute("UPDATE actions SET status='replaced', verified_at=NULL, verified_size=NULL, verified_mtime=NULL, "
                    "verified_qid=NULL, note=COALESCE(note,'')||? WHERE id=?",
                    ("; checked again after an update (an earlier version could count an imported result)", r[0]))
        if r[1]:
            # its result can't be told apart from an imported one, so it waits for a deep check made here
            con.execute("UPDATE files SET imported=1 WHERE pkey=?", (key_of(r[1]),))
            con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL",
                        (now(), key_of(r[1])))
    con.execute("PRAGMA user_version=9")


def _repair_v10(con) -> None:
    """Once: repair v9 (0.3.0-beta.10) reopened verified replacements only. A replacement still waiting for its
    check (replaced, superseded, or paused after a search) could also rest on a result that a database imported
    by an earlier version put on its new copy, so every such new copy waits for a deep check made here.
    Nothing is deleted or moved by this."""
    for r in con.execute("SELECT new_path FROM actions WHERE imported IS NULL AND new_path IS NOT NULL AND "
                         "(status IN ('replaced','superseded') OR (status='needs_attention' AND stage='searched'))"
                         ).fetchall():
        k = key_of(r[0])
        con.execute("UPDATE files SET imported=1 WHERE pkey=? AND imported IS NULL", (k,))
        con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL", (now(), k))
    con.execute("PRAGMA user_version=10")


def _repair_v11(con) -> None:
    """Once: from 0.3.0-beta.12 a replacement is verified only by a deep check this PC recorded after it arrived
    (files.local_deep_at, which no import ever copies). Earlier versions could verify on a result that came from
    an imported database, so every verified replacement goes back to waiting, its new copy is queued for that
    check, and its quarantine period starts again from it. Nothing is deleted or moved by this."""
    for r in con.execute("SELECT id, new_path FROM actions WHERE status='verified' AND imported IS NULL").fetchall():
        con.execute("UPDATE actions SET status='replaced', verified_at=NULL, verified_size=NULL, verified_mtime=NULL, "
                    "verified_qid=NULL, note=COALESCE(note,'')||? WHERE id=?",
                    ("; checked again after an update (only a check made on this PC counts now)", r[0]))
        if r[1]:
            con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL",
                        (now(), key_of(r[1])))
    con.execute("PRAGMA user_version=11")


def _repair_v12(con) -> None:
    """Once: from 0.3.0-beta.13 a replacement is verified only by a deep check this PC made of that exact file
    (its fingerprint is kept with the check). Every verified replacement goes back to waiting for such a check,
    and its quarantine period starts again from it. Nothing is deleted or moved by this."""
    for r in con.execute("SELECT id, new_path FROM actions WHERE status='verified' AND imported IS NULL").fetchall():
        con.execute("UPDATE actions SET status='replaced', verified_at=NULL, verified_size=NULL, verified_mtime=NULL, "
                    "verified_qid=NULL, note=COALESCE(note,'')||? WHERE id=?",
                    ("; checked again after an update (a check now has to be of this exact file)", r[0]))
        if r[1]:
            con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL",
                        (now(), key_of(r[1])))
    con.execute("PRAGMA user_version=12")


def counter(con, name: str) -> int:
    """A number kept in this database, 0 when there's none yet."""
    con.execute("CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value INTEGER)")
    r = con.execute("SELECT value FROM counters WHERE name=?", (name,)).fetchone()
    return r[0] if r else 0


def set_counter(con, name: str, value: float) -> None:
    con.execute("CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value INTEGER)")
    con.execute("INSERT INTO counters(name, value) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                (name, int(value)))


def next_seq(con) -> int:
    """The next number in this database's own order of events (never a clock: a check counts for a replacement
    only if it came after the replacement arrived, in this order)."""
    con.execute("CREATE TABLE IF NOT EXISTS counters(name TEXT PRIMARY KEY, value INTEGER)")
    con.execute("INSERT INTO counters(name, value) VALUES('events', 1) "
                "ON CONFLICT(name) DO UPDATE SET value=value+1")
    return con.execute("SELECT value FROM counters WHERE name='events'").fetchone()[0]


def _repair_v13(con) -> None:
    """Once: from 0.3.0-beta.14 a replacement is verified only by a deep check this PC made of that exact file,
    held so nothing could change it during the check, after the replacement's arrival in this database's own
    order of events. Every verified replacement goes back to waiting; every replacement waiting for its check
    gets an arrival in that order now, so the check it needs is one made from now on. Nothing is deleted or
    moved by this."""
    for r in con.execute("SELECT id, new_path FROM actions WHERE status='verified' AND imported IS NULL").fetchall():
        con.execute("UPDATE actions SET status='replaced', verified_at=NULL, verified_size=NULL, verified_mtime=NULL, "
                    "verified_qid=NULL, note=COALESCE(note,'')||? WHERE id=?",
                    ("; checked again after an update (a check now has to follow its arrival)", r[0]))
    for r in con.execute("SELECT id, new_path FROM actions WHERE imported IS NULL AND new_path IS NOT NULL AND "
                         "(status IN ('replaced','superseded') OR (status='needs_attention' AND stage='searched'))"
                         ).fetchall():
        con.execute("UPDATE actions SET arrival_seq=? WHERE id=?", (next_seq(con), r[0]))
        con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL",
                    (now(), key_of(r[1])))
    con.execute("PRAGMA user_version=13")


def _repair_v14(con) -> None:
    """Once: a replacement's label is the name of your own file, never a title Sonarr/Radarr sent (which can
    be any text). Labels saved by earlier versions are replaced."""
    import os as _os
    for r in con.execute("SELECT id, path FROM actions").fetchall():
        if r[1]:
            con.execute("UPDATE actions SET label=? WHERE id=?", (_os.path.splitext(_os.path.basename(r[1]))[0], r[0]))
    con.execute("PRAGMA user_version=14")


def _repair_v15(con) -> None:
    """Once: notes earlier versions wrote after blocklisting quoted the release name a server sent (any text);
    they're replaced by a fixed note."""
    con.execute("UPDATE actions SET note=? WHERE note LIKE '%blocklisted release:%'",
                ("blocklisted the release it came from (the earlier note isn't shown: it quoted a server's text)",))
    con.execute("PRAGMA user_version=15")


def _repair_v16(con) -> None:
    """Once: a replacement's new path saved by an earlier version is written the way your inventory has it (a
    server could name it with "." or ".." in it); one that can't be matched goes back to waiting for its own
    arrival and check (nothing is deleted on its word)."""
    import os as _os
    for r in con.execute("SELECT id, new_path, status FROM actions WHERE new_path IS NOT NULL").fetchall():
        p = r[1]
        canon = _os.path.normpath(p)
        if canon == p and not any(x in (".", "..") for x in p.replace("/", "\\").split("\\")):
            continue
        # written without "." and "..", in the spelling it was given (never another file's spelling); it has to
        # pass its own check again before anything is deleted on its word
        con.execute("UPDATE actions SET new_path=?, status=CASE WHEN status='verified' THEN 'replaced' ELSE status "
                    "END, verified_at=NULL, verified_proof=NULL WHERE id=?", (canon, r[0]))
    con.execute("PRAGMA user_version=16")


# What was known of a file before a re-check (verdict_before): what a check made here found, not one on another PC, or
# your mark. A finding that still waits to be read again, and that no other check has made, stays what it was.
BEFORE_SQL = """CASE WHEN imported=1 THEN NULL
    WHEN COALESCE(hash_again, 0)=1 AND hash_status=verdict AND
         verdict NOT IN (COALESCE(probe_status, ''), COALESCE(deep_status, '')) THEN verdict_before
    WHEN user_override='replace' THEN CASE WHEN 'corrupt' IN (COALESCE(probe_status, ''), COALESCE(deep_status, ''),
                                                              COALESCE(hash_status, '')) THEN 'corrupt' END
    ELSE COALESCE(verdict, verdict_before) END"""


def _repair_v17(con) -> None:
    """Once: files called damaged for zero bytes are looked at again. Earlier versions also counted the room some
    programs leave free inside a good file. What reading the whole file found stays until it's read again, and a file
    whose deep check found damage of its own keeps that."""
    con.execute(f"UPDATE files SET hash_again=1, verdict_before={BEFORE_SQL} WHERE hash_status IN "
                "('corrupt','suspect') AND hash_detail LIKE '%zero bytes%'")
    # (a changed checksum kept the date of the last good read, which its text has as well)
    con.execute("UPDATE files SET hash_at=verdict_at WHERE hash_status IN ('corrupt','suspect') AND "
                "hash_detail LIKE '%bitrot%' AND verdict_at > hash_at")
    con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE queued IS NULL AND user_override IS NULL AND "
                "COALESCE(deep_status, '')!='corrupt' AND probe_status IN ('corrupt','suspect') AND "
                "probe_detail LIKE '%sampled block%zero bytes%'", (now(),))
    con.execute("PRAGMA user_version=17")


# never copied from another database: they record what was done on this PC
LOCAL_ONLY = {"release_group", "tdarr_note", "changed_at", "restored_check", "hash_error", "hash_error_at",
              "fresh_left", "verdict_before", "local_deep_at", "local_deep_qid", "local_deep_fid", "local_deep_seq",
              "local_deep_proof", "mark_fid", "mark_qid", "arrival_seq",
              "verified_proof", "verified_seq", "wait_reason", "wait_kind", "wait_since", "restore_unmonitored",
              "restore_asked"}


def restored_ids(con) -> set:
    """Fingerprints of the files you restored from quarantine."""
    return {r[0] for r in con.execute("SELECT quarantine_qid FROM actions WHERE status='restored' AND "
                                      "imported IS NULL AND quarantine_qid IS NOT NULL")}


def note_restored(con, pkey: str, restored: bool) -> None:
    """Whether the file its last check read is one you restored (told by its fingerprint). See RESTORED_SQL."""
    con.execute(f"UPDATE files SET restored_check={_LAST_CHECK if restored else 'NULL'} WHERE pkey=?", (pkey,))


def check_proof(seq, qid, status) -> str:
    """Written by a deep check of this version as it finishes (the file held, read through its own final path):
    its event number, the file's fingerprint and the result. A check an earlier version made has none, and any
    later check changes what it should be."""
    import hashlib
    return hashlib.sha256(f"fm-check-1|{seq}|{qid}|{status}".encode()).hexdigest()[:32]


def verification_proof(action_id, arrival_seq, deep_seq, deep_qid) -> str:
    """What this version records when it verifies a replacement: which check of which file, after which arrival.
    An older version never writes it, and a check it makes (or a new file at the path) changes what it should be,
    so a verification this version didn't make never allows an original to be deleted."""
    import hashlib
    return hashlib.sha256(f"fm-verified-2|{action_id}|{arrival_seq}|{deep_seq}|{deep_qid}".encode()).hexdigest()[:32]


FALSE_ALARM = "%Consider increasing the value for the 'analyzeduration'%"


def _repair_v2(con) -> None:
    """Once, after upgrading to 0.2: before 0.2 a harmless two-line ffmpeg warning about subtitle tracks
    (common in 4K remuxes) was counted as decode errors, so good files were judged corrupt. Their deep
    checks are thrown away to be done again, and replacements whose new copy was wrongly judged bad go
    back to waiting for that copy's check (nothing is replaced or deleted by this)."""
    bad = [r[0] for r in con.execute("SELECT pkey FROM files WHERE deep_detail LIKE ?", (FALSE_ALARM,))]
    for k in bad:
        con.execute("UPDATE files SET deep_status=NULL, deep_at=NULL, deep_detail=NULL, deep_errors=NULL "
                    "WHERE pkey=?", (k,))
        r = con.execute("SELECT * FROM files WHERE pkey=?", (k,)).fetchone()
        con.execute("UPDATE files SET verdict=? WHERE pkey=?", (compute_verdict(r), k))
    if bad:
        keys = set(bad)
        for a in con.execute("SELECT id, new_path FROM actions WHERE status='superseded' AND new_path IS NOT NULL").fetchall():
            if key_of(a["new_path"]) in keys:
                con.execute("UPDATE actions SET status='replaced', note=COALESCE(note,'')||? WHERE id=?",
                            ("; its new copy is being checked again (an earlier check was wrong)", a["id"]))
    con.execute("PRAGMA user_version=2")


def _repair_v3(con) -> None:
    """Once, after upgrading: every deep result judged on the number of error messages was counted the old
    (wrong) way, whatever example it shows, so all of them are checked again. Replacements whose new copy
    was judged that way go back to waiting for that copy's check. Nothing is moved or deleted by this."""
    keys = [r[0] for r in con.execute("SELECT pkey FROM files WHERE deep_status IN ('corrupt','suspect') "
                                      "AND deep_detail GLOB '[0-9]* decode errors*'")]
    for k in keys:
        con.execute("UPDATE files SET deep_status=NULL, deep_at=NULL, deep_detail=NULL, deep_errors=NULL "
                    "WHERE pkey=?", (k,))
        r = con.execute("SELECT * FROM files WHERE pkey=?", (k,)).fetchone()
        con.execute("UPDATE files SET verdict=? WHERE pkey=?", (compute_verdict(r), k))
    keys = set(keys)
    for a in con.execute("SELECT id, new_path FROM actions WHERE status IN ('superseded','needs_attention') "
                         "AND new_path IS NOT NULL AND stage='searched'").fetchall():
        if key_of(a["new_path"]) in keys:
            con.execute("UPDATE actions SET status='replaced', note=COALESCE(note,'')||? WHERE id=?",
                        ("; its new copy is being checked again (an earlier check was wrong)", a["id"]))
    con.execute("PRAGMA user_version=3")


def _repair_v5(con) -> None:
    """Once, after upgrading to 0.2.1: ffmpeg 7/8 messages from good files (Dolby Vision profile 7, HEVC
    after a jump, audio after a jump) were counted as damage. Every deep result judged on the number of error
    messages is thrown away to be done again. Replacements are left as they are: a paused one completes on
    its own once its new copy passes the new check (the pause covers the whole item until then). Nothing is
    moved or deleted by this."""
    keys = [r[0] for r in con.execute("SELECT pkey FROM files WHERE deep_status IN ('corrupt','suspect') "
                                      "AND deep_detail GLOB '[0-9]* decode errors*'")]
    for k in keys:
        con.execute("UPDATE files SET deep_status=NULL, deep_at=NULL, deep_detail=NULL, deep_errors=NULL "
                    "WHERE pkey=?", (k,))
        r = con.execute("SELECT * FROM files WHERE pkey=?", (k,)).fetchone()
        con.execute("UPDATE files SET verdict=? WHERE pkey=?", (compute_verdict(r), k))
    con.execute("PRAGMA user_version=5")


def _repair_v6(con) -> None:
    """Once, after upgrading to 0.2.1-beta.2: what ffmpeg says while opening a file (cover art, subtitles, the
    first audio frames) was counted once per sample, an audio track this ffmpeg can't decode kept every sample
    reading to the end of the file, and a file that doesn't record its length was called corrupt. Every deep
    result judged on the number of error messages or cut short by a timeout, and every "duration missing" quick
    result, is thrown away to be done again. Replacements are left as they are. Nothing is moved or deleted."""
    keys = [r[0] for r in con.execute("SELECT pkey FROM files WHERE deep_status IN ('corrupt','suspect') AND "
                                      "(deep_detail GLOB '[0-9]* decode errors*' OR deep_detail LIKE "
                                      "'%decode timed out at%')")]
    for k in keys:
        con.execute("UPDATE files SET deep_status=NULL, deep_at=NULL, deep_detail=NULL, deep_errors=NULL "
                    "WHERE pkey=?", (k,))
    nolen = [r[0] for r in con.execute("SELECT pkey FROM files WHERE probe_status='corrupt' AND "
                                       "probe_detail='duration missing or too short (0.0s)'")]
    for k in nolen:
        con.execute("UPDATE files SET probe_status=NULL, probe_at=NULL, probe_detail=NULL, deep_status=NULL, "
                    "deep_at=NULL, deep_detail=NULL, deep_errors=NULL WHERE pkey=?", (k,))
    for k in keys + nolen:
        r = con.execute("SELECT * FROM files WHERE pkey=?", (k,)).fetchone()
        con.execute("UPDATE files SET verdict=? WHERE pkey=?", (compute_verdict(r), k))
    con.execute("PRAGMA user_version=6")


def _repair_v1(con) -> None:
    """Once, after upgrading to 0.2: verdicts follow the new rules (a short runtime is no longer
    "corrupt"), and checksums left unverifiable by an old re-check bug are verified again."""
    con.execute("UPDATE files SET hash_status='ok', hash_at=0 WHERE hash IS NOT NULL AND hash_status IS NULL")
    for r in con.execute("SELECT * FROM files").fetchall():
        v = compute_verdict(r)
        if v != r["verdict"]:
            con.execute("UPDATE files SET verdict=? WHERE pkey=?", (v, r["pkey"]))
    con.execute("PRAGMA user_version=1")


def read_error(r) -> str | None:
    """Why the whole file couldn't be read last time. (Going back to an earlier version leaves an old one behind: it
    no longer counts once the file was read, or changed, after it.)"""
    keys = r.keys() if hasattr(r, "keys") else r
    if "hash_error" not in keys or not r["hash_error"]:
        return None
    return r["hash_error"] if (r["hash_error_at"] or 0) >= max(r["hash_at"] or 0, r["changed_at"] or 0) else None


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
            or r["plex_flag"] or read_error(r):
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
    # a re-check never switches off silent-corruption detection for the file. What reading the whole file found stays
    # until it has been read again: the samples of the other checks could miss it, and the file would pass as OK.
    # (verdict_before: found by a check made here, not elsewhere or only marked by you)
    cur = con.execute(f"""UPDATE files SET probe_at=NULL, probe_status=NULL, probe_detail=NULL, deep_at=NULL,
                          deep_status=NULL, deep_detail=NULL, deep_errors=NULL,
                          hash_again=CASE WHEN hash_status IN ('corrupt','suspect') THEN 1 ELSE hash_again END,
                          hash_detail=CASE WHEN hash_status IN ('corrupt','suspect') THEN hash_detail END,
                          hash_status=CASE WHEN hash_status IN ('corrupt','suspect') THEN hash_status
                                           WHEN hash IS NOT NULL THEN 'ok' END,
                          hash_at=CASE WHEN hash IS NOT NULL THEN 0 ELSE hash_at END,
                          verdict_before={BEFORE_SQL}, verdict=NULL WHERE {where}""",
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


def start_queued_rechecks(con, where: str = "1", params=()) -> int:
    """At the start of a run: files queued for a re-check (those matching `where`) lose their old results and go
    first."""
    n = reset_checks(con, f"queued='recheck' AND ({where})", params)
    con.execute(f"UPDATE files SET queued='rechecking' WHERE queued='recheck' AND ({where})", params)
    con.commit()
    return n


def finish_rechecks(con) -> int:
    """Re-checks whose checks are complete (deep check done, or the quick check already found it broken)."""
    cur = con.execute("UPDATE files SET queued=NULL, queued_at=NULL WHERE queued='rechecking' AND probe_at IS NOT "
                      "NULL AND (deep_status IS NOT NULL OR probe_status NOT IN ('ok','suspect'))")
    con.commit()
    return cur.rowcount


def set_override(con, pkey: str, value: str | None, seen: tuple | None = None) -> str | None:
    """Save (or clear) your mark on a file. Returns its verdict. seen: the size and modified time of the file you were
    shown: when there's another one at its path by now, nothing is saved (None)."""
    same = " AND size IS ? AND mtime IS ?" if seen else ""
    cur = con.execute("UPDATE files SET user_override=?, mark_fid=NULL, mark_qid=NULL WHERE pkey=?" + same,
                      (value, pkey, *(seen or ())))
    v = refresh_verdict(con, pkey) if cur.rowcount else None
    con.commit()
    return v


def import_database(con, other_path: str) -> dict:
    """Copy files/actions/runs from another database with the same layout (e.g. an earlier
    script version), keeping existing rows. Returns counts."""
    src = sqlite3.connect(other_path)
    src.row_factory = sqlite3.Row
    counts = {}
    top = con.execute("SELECT COALESCE(MAX(id), 0) FROM actions").fetchone()[0]
    top_run = con.execute("SELECT COALESCE(MAX(id), 0) FROM runs").fetchone()[0]
    known_files = {r[0] for r in con.execute("SELECT pkey FROM files")}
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
        cols = [c for c in cols if c in mine and c not in LOCAL_ONLY]
        ph = ",".join("?" * len(cols))
        verb = "INSERT OR IGNORE" if key else "INSERT"
        con.executemany(f"{verb} INTO {table}({','.join(cols)}) VALUES({ph})",
                        [tuple(r[c] for c in cols) for r in rows])
        counts[table] = len(rows)
    live = {r[1] for r in con.execute("PRAGMA table_info(actions)")}
    if "delete_requested" in live:
        con.execute("UPDATE actions SET delete_requested=NULL, delete_risk_ok=NULL WHERE id > ?", (top,))
    if "imported" in {r[1] for r in con.execute("PRAGMA table_info(runs)")}:
        con.execute("UPDATE runs SET imported=1 WHERE id > ?", (top_run,))   # history: never counted or bounding
    # imported replacements are display-only history: they never count as evidence, strikes or allowance,
    # are never verified, purged or recovered, and keep their stage (an unsettled delete stays unsettled)
    con.execute("UPDATE actions SET imported=1, item_key='imported:'||COALESCE(item_key,''), auto_attempt=NULL, "
                "delete_requested=NULL, delete_risk_ok=NULL WHERE id > ?", (top,))
    con.execute("UPDATE actions SET status='needs_attention' "
                "WHERE id > ? AND status NOT IN ('purged','restored','rolled_back','resolved')", (top,))
    # their text came from elsewhere: a fixed note, and the label is your own file's name
    import os as _os
    for r in con.execute("SELECT id, path FROM actions WHERE id > ?", (top,)).fetchall():
        con.execute("UPDATE actions SET note=?, label=? WHERE id=?",
                    ("imported from another database: check it before anything happens",
                     _os.path.splitext(_os.path.basename(r[1] or ""))[0], r[0]))
    # imported files are display-only history: their verdicts never count as a check made here (no
    # replacement is verified, nothing is deleted on their word), and an imported "replace this" mark would
    # skip the fresh check, so they come in unmarked. A check made here clears the import mark.
    live_files = {r[1] for r in con.execute("PRAGMA table_info(files)")}
    for k in {r[0] for r in con.execute("SELECT pkey FROM files")} - known_files:
        con.execute("UPDATE files SET user_override=NULL WHERE pkey=? AND user_override='replace'", (k,))
        if "imported" in live_files:
            con.execute("UPDATE files SET imported=1 WHERE pkey=?", (k,))
            # a problem found elsewhere is checked here first (it can't start a replacement until then)
            con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL "
                        "AND verdict IN ('corrupt','suspect')", (now(), k))
    con.commit()
    src.close()
    return counts

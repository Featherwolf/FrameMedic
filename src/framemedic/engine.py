"""The scan engine: inventory, checks, replacements, follow-ups. Used by both the GUI and the CLI."""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import functools
import hashlib
import json
import logging
import logging.handlers
import os
import random
import re
import threading
import time

from . import APP_ID, active_hours, checks, credstore, drives, live as live_mod, paths, proc, settings as settings_mod, smart, store
from .clients import ApiError, Arr, Bazarr, MediaBrowser, Plex, Sabnzbd, Tdarr, shares_saved_key
from .util import fmt_ts, key_of, now, quick_id

log = logging.getLogger("framemedic")


def setup_logging(console: bool = False, level=logging.INFO) -> None:
    if getattr(log, "_configured", False):
        return
    log.setLevel(level)
    # activity.log (0.3.0-beta.15 on): written only by versions that never put a server's text or a key in a
    # message, so it's the one exports include; earlier versions wrote framemedic.log
    fh = logging.handlers.TimedRotatingFileHandler(os.path.join(paths.log_dir(), "activity.log"),
                                                   when="midnight", backupCount=30, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    log.addHandler(fh)
    if console:
        import sys
        if sys.stdout is not None:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
            log.addHandler(sh)
    log._configured = True


class SetupError(RuntimeError):
    """Something the user has to fix before a scan can run. page: where it's fixed ("settings:tools",
    "connections"), so the window can offer to go there."""

    def __init__(self, msg: str = "", page: str | None = None):
        super().__init__(msg)
        self.page = page


class Context:
    """Everything a run needs. Build with Context.create(settings)."""

    def __init__(self, s: dict):
        self.settings = s
        self.tools = proc.find_tools(s["tools"])
        self.cfg = settings_mod.engine_config(s, self.tools)
        self.arrs: dict[str, Arr] = {}
        for c in s["connections"]:
            if not settings_mod.connected(c):
                continue
            key, state = credstore.connection_key_for(c["id"], c["url"])  # only for the address it was saved for
            if state in ("moved", "unconfirmed"):
                log.warning("%s: %s; %s", c.get("name") or c["kind"],
                            *(credstore.MOVED if state == "moved" else credstore.UNCONFIRMED))
            if key:
                self.arrs[c["id"]] = Arr(c["kind"], c["url"], key, settings_mod.path_maps(c), c["name"], c["id"])
        self.plex = None
        if s["plex"].get("enabled"):
            tok, state = credstore.plex_token_for(s["plex"]["url"])
            if state in ("moved", "unconfirmed"):
                log.warning("Plex: %s; %s", *(credstore.MOVED if state == "moved" else credstore.UNCONFIRMED))
            if tok:
                self.plex = Plex(s["plex"]["url"], tok)
        # every media server in use: [(kind, client)]: read, and asked to rescan a folder a file moved
        self.media_servers: list[tuple[str, object]] = [("plex", self.plex)] if self.plex else []
        for kind in ("jellyfin", "emby"):
            if s.get(kind, {}).get("enabled"):
                key, state = credstore.media_key_for(kind, s[kind]["url"])
                if state in ("moved", "unconfirmed"):
                    log.warning("%s: %s; %s", MediaBrowser.NAMES[kind],
                                *(credstore.MOVED if state == "moved" else credstore.UNCONFIRMED))
                if key:
                    self.media_servers.append((kind, MediaBrowser(kind, s[kind]["url"], key,
                                                                  settings_mod.media_maps(s, kind))))
        self.sab = self.bazarr = None         # optional services (0.4.0): only with a key saved for their address
        for kind, cls in (("sabnzbd", Sabnzbd), ("bazarr", Bazarr)):
            if (s.get(kind) or {}).get("enabled"):
                key, state = credstore.key_for(kind, s[kind]["url"])
                if state in ("moved", "unconfirmed"):
                    log.warning("%s: %s; %s", cls.name, *(credstore.MOVED if state == "moved" else credstore.UNCONFIRMED))
                if key:
                    setattr(self, "sab" if kind == "sabnzbd" else "bazarr", cls(s[kind]["url"], key))
        self.tdarr = None                     # (its key is optional: Tdarr's own sign-in may be off)
        if (s.get("tdarr") or {}).get("enabled"):
            key, state = credstore.key_for("tdarr", s["tdarr"]["url"])
            if state in ("moved", "unconfirmed"):
                log.warning("Tdarr: %s; %s", *(credstore.MOVED if state == "moved" else credstore.UNCONFIRMED))
            else:
                self.tdarr = Tdarr(s["tdarr"]["url"], key, settings_mod.media_maps(s, "tdarr"))
        self.cancel = threading.Event()      # Stop: finish what's in flight, then stop
        self.stop_now = threading.Event()    # Stop now: abandon in-flight checks too
        self.progress = lambda phase, done, total, current="": None
        proc.set_priority(s["schedule"].get("priority", "below_normal"))

    def conn_name(self, conn_id: str) -> str:
        a = self.arrs.get(conn_id)
        if a:
            return a.name
        c = next((c for c in self.settings["connections"] if c["id"] == conn_id), None)
        return c["name"] if c else conn_id

    def validate(self) -> None:
        if not self.tools["ffprobe"] or not self.tools["ffmpeg"]:
            raise SetupError("ffmpeg and ffprobe weren't found. Install FFmpeg (for example 'winget install "
                             "Gyan.FFmpeg'), or set where it is in Settings > App > Tools.", "settings:tools")
        if not self.cfg["general"]["roots"]:
            raise SetupError("No library folders yet. Add Sonarr, Radarr or a folder under Connections.",
                             "connections")


# ---------------------------------------------------------------------------- inventory

def junk_kind(name: str, cfg: dict) -> str | None:
    """'dangerous' (programs, scripts, shortcuts), 'leftover' (partial downloads, archives) or None."""
    j = cfg.get("junk", {})
    if not j.get("enabled", True):
        return None
    low = name.lower()
    ext = os.path.splitext(low)[1]
    if ext in {e.lower() for e in j.get("dangerous", [])}:
        return "dangerous"
    if ext in {e.lower() for e in j.get("leftover", [])} or low.endswith(".mkv.part") or ".partial" in low:
        return "leftover"
    return None


def walk_roots(cfg: dict, junk: list | None = None, failed: list | None = None):
    """Yield (root, path, size, mtime) for every video file; append junk files to `junk` and folders that
    couldn't be read to `failed`. A folder that is itself another library folder is left to that one,
    so every file belongs to the innermost library folder it's in."""
    exts = {e.lower() for e in cfg["checks"]["extensions"]}
    skips = [s.lower() for s in cfg["checks"]["skip_name_contains"]]
    # never scan quarantine (a library folder can be a whole drive, or contain the chosen folder)
    qname = cfg["replace"]["quarantine_dirname"].lower()
    qdirs = {os.path.normcase(os.path.normpath(q)) for q in quarantine_dirs(cfg)}
    roots = list(cfg["general"]["roots"])
    other_roots = {os.path.normcase(os.path.normpath(r)) for r in roots}
    real_q = [settings_mod._real(q) for q in quarantine_dirs(cfg)]
    for root in roots:
        stack = [root]
        skip = set(qdirs)
        if real_q:                 # a quarantine folder inside this library, as written under it (links, short names)
            rr = settings_mod._real(root)
            skip |= {os.path.normcase(os.path.normpath(os.path.join(root, os.path.relpath(q, rr))))
                     for q in real_q if q != rr and settings_mod._inside(q, rr)}
        while stack:
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    entries = list(it)
            except OSError as ex:
                log.warning("cannot read folder %s: %s", d, ex)
                if failed is not None:
                    failed.append(d)
                continue
            if d != root and any(e.name == QUARANTINE_MARK for e in entries):
                continue                      # a quarantine folder (also one used before)
            for e in entries:
                try:
                    e.name.encode()
                except UnicodeEncodeError:             # (half an emoji: can't be saved)
                    log.warning("left out, because its name isn't valid text - rename it to have it checked: %s",
                                ascii(e.path))
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        n = os.path.normcase(os.path.normpath(e.path))
                        if real_q and (e.is_symlink() or getattr(e, "is_junction", lambda: False)()):
                            # a junction: the quarantine folder may be reached through it under another name
                            rj = settings_mod._real(e.path)
                            if any(settings_mod._inside(rj, q) for q in real_q):
                                continue
                            skip |= {os.path.normcase(os.path.normpath(os.path.join(e.path, os.path.relpath(q, rj))))
                                     for q in real_q if settings_mod._inside(q, rj)}
                        if e.name.lower() != qname and n not in skip and n not in other_roots:
                            stack.append(e.path)
                    elif os.path.splitext(e.name)[1].lower() in exts and \
                            not any(s in e.name.lower() for s in skips):
                        st = e.stat()
                        yield root, e.path, st.st_size, st.st_mtime
                    elif junk is not None:
                        kind = junk_kind(e.name, cfg)
                        if kind:
                            st = os.stat(e.path, follow_symlinks=False)     # with its file ID (as listed)
                            junk.append((root, e.path, kind, st.st_size, st.st_mtime, str(st.st_ino)))
                except OSError:
                    continue


def _file_id(path) -> str | None:
    """The file's volume and file ID: the same file after a rename or a move on its volume, a new one after a
    copy or a new download. None if it can't be read."""
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    return f"{st.st_dev}:{st.st_ino}" if st.st_ino else None


def _moved_files(con, new_rows: list, gone: list, progress=lambda text: None) -> dict:
    """Files renamed or moved since the last listing (by Sonarr/Radarr, another program or you), to keep their check
    results instead of being checked again as new. Never by name: a true rename or move keeps a file's volume
    and file ID and its modified time, so the new file needs the file ID, size, modified time (1 s) and
    fingerprint its deep check recorded, or a scan after you marked it as fine (see _marked_files), matched
    one-to-one (a file checked before 0.4.0-beta.2 has no ID recorded: it's checked again). A copy to another
    drive, a new download of the same release (same size and ends, new time) or a file you marked "Replace on
    next run" is checked as new; a file with a replacement under way is left as it is. Returns the new files whose
    content matches, by the old key; saves nothing."""
    if not new_rows or not gone:
        return {}
    busy = set()
    for r in con.execute("SELECT pkey, new_path FROM actions WHERE status IN ('pending','in_progress','replaced',"
                         "'needs_attention')"):
        busy.add(r[0])
        if r[1]:
            busy.add(key_of(r[1]))
    by_size: dict = {}
    for i in range(0, len(gone), 500):
        part = gone[i:i + 500]
        for r in con.execute("SELECT pkey, path, size, mtime, local_deep_qid, local_deep_fid, mark_qid, mark_fid, "
                             "user_override, last_seen, probe_at, deep_at FROM files "
                             f"WHERE pkey IN ({','.join('?' * len(part))}) AND "
                             "(local_deep_qid IS NOT NULL AND local_deep_fid IS NOT NULL OR mark_fid IS NOT NULL)", part):
            if r["pkey"] not in busy and r["user_override"] != "replace":
                by_size.setdefault(r["size"], []).append(r)
    pairs: dict = {}                       # gone key -> the new files whose content matches it
    for n, row in enumerate(new_rows, 1):
        if n % 100 == 0:                   # (minutes, when a whole library was renamed)
            progress(f"Looking for renamed files ({n:,} of {len(new_rows):,})")
        k, path, root, size, mtime = row
        cands = by_size.get(size, [])
        if not cands:
            continue
        drive = os.path.splitdrive(path)[0].lower()
        cands = [g for g in cands if os.path.splitdrive(g["path"] or "")[0].lower() == drive
                 and g["mtime"] is not None and abs(float(g["mtime"]) - float(mtime)) <= 1]
        if not cands:
            continue
        fid = _file_id(path)                  # the same file on its volume: a copy or new download has a new ID
        cands = [g for g in cands if fid and fid in (g["local_deep_fid"], g["mark_fid"])]
        if not cands:
            continue
        q = quick_id(path)
        hits = [g for g in cands if q and (fid, q) in ((g["local_deep_fid"], g["local_deep_qid"]),
                                                       (g["mark_fid"], g["mark_qid"]))]
        if len(hits) > 1:                            # (one from before an earlier renaming can still be there)
            order = [(g["user_override"] == "ignore", max(g[t] or 0 for t in ("last_seen", "probe_at", "deep_at")))
                     for g in hits]
            hits = [g for g, o in zip(hits, order) if o == max(order)]
        if len(hits) == 1:
            pairs.setdefault(hits[0]["pkey"], []).append(row)
    return pairs


def _marked_files(con, listed) -> list[tuple]:
    """(file ID, fingerprint, key, size, modified time) of each listed file marked as fine since the last time: what
    tells it when it's renamed. A deep check notes that too, but one the quick check finds fault with never gets one."""
    out = []
    for r in con.execute("SELECT pkey, path, size, mtime FROM files WHERE user_override='ignore' AND "
                         "mark_fid IS NULL").fetchall():
        if r["pkey"] not in listed:
            continue
        try:
            st = os.stat(r["path"])
        except OSError:
            continue
        if st.st_size == r["size"] and abs(st.st_mtime - (r["mtime"] or 0)) <= 1:     # (else it's another file by now)
            fid, q = _file_id(r["path"]), quick_id(r["path"])
            if fid and q:
                out.append((fid, q, r["pkey"], r["size"], r["mtime"]))
    return out


def _carry_moved(con, pairs: dict, ts: float, recheck_moved: bool = False, recheck_days: float = 30) -> set:
    """Give moved files (see _moved_files) their check results. Returns the keys carried."""
    taken: set = set()
    refolded: list = []
    for gk, rows in pairs.items():
        if len(rows) != 1:
            continue                       # two copies of the same file: neither is surely this file's history
        k, path, root, size, mtime = rows[0]
        old = con.execute("SELECT path, user_override FROM files WHERE pkey=?", (gk,)).fetchone()
        if old is None or old["user_override"] == "replace":
            continue                       # (you marked it since it was read)
        old_path = old["path"] or ""
        con.execute("DELETE FROM files WHERE pkey=?", (k,))
        con.execute("UPDATE files SET pkey=?, path=?, root=?, mtime=?, last_seen=? WHERE pkey=?",
                    (k, path, root, mtime, ts, gk))
        taken.add(gk)
        if os.path.normcase(os.path.dirname(old_path)) != os.path.normcase(os.path.dirname(path)):
            refolded.append(k)
    # Moved to another folder, with "Check files again when they're moved" on: an OK (or unchecked) file not
    # deep-checked within the window is checked again in its normal place in the scan order (never ahead of it;
    # its checksum stays the baseline); a broken or suspect one keeps its findings (a new sampled check could miss
    # the damage).
    again = 0
    if not recheck_moved:
        refolded = []
    recent = ts - 86400 * max(0.0, float(recheck_days or 0))
    for i in range(0, len(refolded), 500):
        part = refolded[i:i + 500]
        where = (f"pkey IN ({','.join('?' * len(part))}) AND (verdict IS NULL OR verdict='ok') "
                 "AND (deep_at IS NULL OR deep_at < ?)")
        again += store.reset_checks(con, where, (*part, recent))
    if taken:
        log.info("%d file(s) renamed or moved: their check results are kept (same size, time and fingerprint)%s",
                 len(taken) - again, f"; {again} OK file(s) moved to another folder are checked again" if again else "")
    return taken


def sync_inventory(con, ctx: Context) -> dict:
    cfg = ctx.cfg
    t0 = now()
    offline = []
    for root in cfg["general"]["roots"]:
        q_cfg = {"connections": [], "folders": [], "replace": cfg["replace"]}
        why = settings_mod.library_problem(q_cfg, root)
        if why:
            offline.append(root)
            log.warning("library folder %d isn't scanned: %s", _root_no(cfg, root), why)
            continue
        if settings_mod.holds_quarantine(q_cfg, root):
            # scanned without the quarantine folder (walk_roots leaves it out); the Dashboard asks to move it
            log.warning("library folder %d holds the quarantine folder: it's scanned without it; choose a "
                        "quarantine folder outside every library", _root_no(cfg, root))
        try:
            with os.scandir(root) as it:
                empty = not any(True for _ in it)
        except OSError:
            empty = None
        if empty is None or empty:
            offline.append(root)
            log.warning("library folder %d is %s - skipping it this run (its files are kept as they are; "
                        "Connections lists them in order)", _root_no(cfg, root),
                        "not reachable" if empty is None else "empty")
    if offline and len(offline) == len(cfg["general"]["roots"]):
        what = "The library folder can't" if len(offline) == 1 else f"None of the {len(offline)} library folders can"
        raise SetupError(f"{what} be reached. Are the drives online, and are the folders still at the paths set under "
                         "Connections?", "connections")
    if offline:
        cfg = {**cfg, "general": {**cfg["general"],
                                  "roots": {r: c for r, c in cfg["general"]["roots"].items() if r not in offline}}}
    ctx.progress("inventory", 0, 0, "Listing library files")
    known = {r["pkey"]: (r["size"], r["mtime"], r["root"])
             for r in con.execute("SELECT pkey,size,mtime,root FROM files")}
    # a file found new or changed in a library folder listed before counts as new from now (a file copied or moved
    # in keeps its old modified time); the first listing of a folder doesn't make its whole contents new
    listed_roots = {v[2] for v in known.values()}
    off_keys = {r[0] for r in con.execute(
        f"SELECT pkey FROM files WHERE root IN ({','.join('?' * len(offline))})", offline)} if offline else set()
    seen, new, changed = set(), 0, 0
    ts = now()
    junk: list = []
    failed: list = []
    new_rows: list = []
    # Saved in one go once everything was read from the disks, which can take minutes: until then the window can save
    # what you do there. (A file that has changed loses its mark, also one made meanwhile: that was for the file before.)
    found: list[tuple[str, tuple]] = []
    for root, path, size, mtime in walk_roots(cfg, junk, failed):
        k = key_of(path)
        seen.add(k)
        old = known.get(k)
        if old is None:
            found.append(("INSERT OR IGNORE INTO files(pkey,path,root,size,mtime,first_seen,last_seen,changed_at) "
                          "VALUES(?,?,?,?,?,?,?,?)",
                          (k, path, root, size, mtime, ts, ts, ts if root in listed_roots else None)))
            new += 1
            new_rows.append((k, path, root, size, mtime))
        elif old[0] != size or abs((old[1] or 0) - mtime) > 1:
            found.append(("""UPDATE files SET path=?, root=?, size=?, mtime=?, last_seen=?, probe_at=NULL,
                           probe_status=NULL, probe_detail=NULL, duration=NULL, info=NULL, deep_at=NULL,
                           deep_status=NULL, deep_detail=NULL, deep_errors=NULL, plex_flag=NULL,
                           user_override=NULL, verdict=NULL, hash=NULL, hash_at=NULL, hash_status=NULL,
                           hash_detail=NULL, hash_error=NULL, hash_error_at=NULL, hash_again=NULL,
                           deep_bad=NULL, fresh_left=NULL, verdict_before=NULL, meta_status=NULL, meta_detail=NULL,
                           tdarr_note=NULL, changed_at=?
                           WHERE pkey=?""",
                          (path, root, size, mtime, ts, ts, k)))
            changed += 1
        elif old[2] != root:                  # library folders changed: the file belongs to another one now
            found.append(("UPDATE files SET root=? WHERE pkey=?", (root, k)))
        if len(seen) % 2000 == 0:
            ctx.progress("inventory", len(seen), 0, f"Listing library files ({len(seen):,})")
    # files in folders that couldn't be read this time aren't gone
    unread = tuple(key_of(d).rstrip("\\/") + os.sep for d in failed)
    # and one whose interrupted replacement isn't settled yet is in quarantine, on its way back: it keeps your mark
    on_its_way = {r[0] for r in con.execute(ON_ITS_WAY_SQL)}
    gone = [k for k in known if k not in seen and k not in off_keys and k not in on_its_way
            and not (unread and k.startswith(unread))]
    ck = cfg.get("checks") or {}
    follow = ck.get("follow_renames", True)
    pairs, marked = {}, []
    if follow:
        pairs = _moved_files(con, new_rows, gone, lambda text: ctx.progress("inventory", len(seen), 0, text))
        marked = _marked_files(con, seen)
    for sql, values in found:
        con.execute(sql, values)
    con.executemany("UPDATE files SET mark_fid=?, mark_qid=? WHERE pkey=? AND user_override='ignore' AND size=? AND "
                    "mtime=?", marked)
    moved = _carry_moved(con, pairs, ts, bool(ck.get("recheck_moved", False)), ck.get("recheck_moved_days", 30))
    gone = [k for k in gone if k not in moved]
    if known and len(gone) > max(500, 0.2 * len(known)):
        log.warning("%d known files are missing (%.0f%%) - not forgetting them this run", len(gone),
                    100 * len(gone) / len(known))
        gone = []
    new -= len(moved)
    for k in gone:
        con.execute("DELETE FROM files WHERE pkey=?", (k,))
    first = {r[0]: r[1] for r in con.execute("SELECT pkey, first_seen FROM junk")}
    con.execute("DELETE FROM junk")
    con.executemany("INSERT OR REPLACE INTO junk(pkey,path,root,kind,size,mtime,first_seen,file_id) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    [(key_of(p), p, r, kind, sz, mt, first.get(key_of(p), ts), fid) for r, p, kind, sz, mt, fid in junk])
    con.commit()
    stats = {"files": len(seen), "new": new, "changed": changed, "gone": len(gone), "moved": len(moved),
             "junk": len(junk),
             "walk_seconds": round(now() - t0), "offline": offline, "unreadable_folders": len(failed)}
    log.info("inventory: %(files)d files, %(new)d new, %(changed)d changed, %(gone)d gone (%(walk_seconds)ds)", stats)
    return stats


def classify_runtime(duration_s: float | None, expected_min: float | None, rc: dict) -> tuple[str | None, str]:
    """Compare a file's length with the runtime Sonarr/Radarr expect. Only too-short files are flagged
    (multi-episode files and extended cuts are longer, which is fine)."""
    if not duration_s or not expected_min or expected_min < 5:
        return None, ""
    ratio = duration_s / 60.0 / expected_min
    text = (f"plays {duration_s / 60:.0f} min but normally runs about {expected_min:.0f} min "
            f"(a sample, trailer, wrong file or a cut-short copy?)")
    if ratio < rc.get("corrupt_below", 0.25):
        return "corrupt", text
    if ratio < rc.get("suspect_below", 0.5):
        return "suspect", text
    return "ok", ""


def _number(v, most: float = 1440) -> float | None:
    """A runtime (minutes) Sonarr/Radarr sent, or None: never converted from text (whose error would quote it),
    and only a plausible one (at most a day)."""
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= most else None


def sync_runtimes(con, ctx: Context, since: float | None = None) -> int:
    """Store the runtime Sonarr/Radarr expect for each file (series runtime / movie runtime). since: only for
    files changed since then (a New files only run)."""
    if not ctx.cfg.get("runtime", {}).get("enabled", True):
        return 0
    expected: dict[str, float] = {}
    by_series_dir: dict[str, float] = {}
    for arr in ctx.arrs.values():
        try:
            if arr.kind == "sonarr":
                for s in arr.series():
                    if _number(s.get("runtime")):
                        by_series_dir[key_of(arr.to_local(s["path"]))] = _number(s.get("runtime"))
            else:
                for m in arr.movies():
                    mf = m.get("movieFile") or {}
                    p = mf.get("path") or (os.path.join(m["path"], mf["relativePath"]) if mf.get("relativePath") else "")
                    if p and _number(m.get("runtime")):
                        expected[key_of(arr.to_local(p))] = _number(m.get("runtime"))
        except ApiError as e:
            log.warning("runtime check: couldn't read %s: %s", arr.name, e)
    n = 0
    rows = con.execute("SELECT pkey, path, root FROM files" + (f" WHERE {NEW_SQL}" if since is not None else ""),
                       (since,) if since is not None else ()).fetchall()
    for r in rows:
        exp = expected.get(r["pkey"])
        if exp is None and by_series_dir:
            rel = os.path.relpath(r["path"], r["root"]) if r["root"] else ""
            parts = rel.split(os.sep)
            low = rel.lower()
            if len(parts) > 1 and "specials" not in low and "season 0" not in low.replace("season 00", "season 0"):
                exp = by_series_dir.get(key_of(os.path.join(r["root"], parts[0])))
        if exp is not None:
            con.execute("UPDATE files SET expected_minutes=? WHERE pkey=?", (exp, r["pkey"]))
            n += 1
    con.commit()
    return n


def apply_runtime_checks(con, ctx: Context) -> int:
    rc = ctx.cfg.get("runtime", {})
    flagged = 0
    for r in con.execute("SELECT pkey, duration, expected_minutes, meta_status FROM files "
                         "WHERE duration IS NOT NULL").fetchall():
        st, text = classify_runtime(r["duration"], r["expected_minutes"], rc) if rc.get("enabled", True) else (None, "")
        if st != r["meta_status"]:
            con.execute("UPDATE files SET meta_status=?, meta_detail=? WHERE pkey=?", (st, text or None, r["pkey"]))
            store.refresh_verdict(con, r["pkey"])
        flagged += st in ("suspect", "corrupt")
    con.commit()
    return flagged


def sync_plex(con, ctx: Context, budget=None) -> int:
    """Ask each media server in use (Plex, Jellyfin, Emby) which library files it couldn't read; those are
    checked first. If a server can't be asked this time, earlier flags are kept rather than cleared."""
    servers = [(k, c) for k, c in getattr(ctx, "media_servers", [("plex", ctx.plex)] if ctx.plex else [])
               if c is not None and ctx.settings.get(k, {}).get("flag_unanalysed", True)]
    if not servers:
        return 0
    roots = list(ctx.cfg["general"]["roots"])
    problems: dict[str, str] = {}
    complete = True
    for kind, client in servers:
        name = getattr(client, "name", "Plex")
        ctx.progress("plex", 0, 0, f"Asking {name} for items it couldn't read")
        try:
            if kind == "plex":
                found = client.media_problems(roots)
            else:
                found = client.media_problems(roots, stop=lambda: ctx.cancel.is_set() or ctx.stop_now.is_set()
                                              or bool(budget and budget.expired()))
                if not getattr(client, "last_complete", True):
                    complete = False              # some items couldn't be read: keep earlier flags
        except Exception as e:
            log.warning("%s check skipped: %s", name, e)
            complete = False
            continue
        log.info("%s: %d library files it couldn't read", name, len(found))
        for k, why in found.items():
            problems[k] = why if k not in problems else problems[k] + "; " + why
    before = {r[0] for r in con.execute("SELECT pkey FROM files WHERE plex_flag IS NOT NULL")}
    if complete:
        con.execute("UPDATE files SET plex_flag=NULL WHERE plex_flag IS NOT NULL")
    n = 0
    for k, why in problems.items():
        n += con.execute("UPDATE files SET plex_flag=? WHERE pkey=?", (why, k)).rowcount
    for k in (before if complete else set()) | set(problems):
        store.refresh_verdict(con, k)
    con.commit()
    return n


# ---------------------------------------------------------------------------- active hours / budget

class Budget:
    """When the current run must stop starting new work.

    deadline: end of FrameMedic active hours (None = no end), or now + `minutes` when given.
    The user's Stop sets ctx.cancel (finish what's in flight); Stop now also sets ctx.stop_now."""

    def __init__(self, ctx: Context, minutes: float | None = None, respect_hours: bool = True):
        s = ctx.cfg["schedule"]
        self.ctx = ctx
        self.reason = None          # why it stopped early: "hours" | "user" | "time"
        if minutes:
            self.deadline = now() + 60 * minutes
            self.kind = "time"
        elif respect_hours:
            end = active_hours.window_end(dt.datetime.now(), s["start_at"], s.get("end_at"))
            self.deadline = end.timestamp() if end else None
            self.kind = "hours"
        else:
            self.deadline = None
            self.kind = "time"
        servers = [c for _k, c in getattr(ctx, "media_servers", [("plex", ctx.plex)] if ctx.plex else [])
                   if c is not None]
        self.servers = servers if s.get("pause_while_plex_transcoding") else []
        self.plex = self.servers[0] if self.servers else None        # kept for older callers
        self._last_plex = 0.0

    def expired(self) -> bool:
        if not self.ctx.cancel.is_set() and stop_requested():
            log.info("stop requested")
            self.ctx.cancel.set()
        if self.ctx.cancel.is_set():
            self.reason = self.reason or "user"
        elif self.deadline is not None and now() >= self.deadline:
            self.reason = self.reason or self.kind
        else:
            return False
        (getattr(self.ctx, "live", None) or live_mod.NULL).stop_seen(self.reason)
        return True

    def wait_if_plex_busy(self) -> bool:
        """False if time ran out (or Stop) while waiting for a media server (Plex, Jellyfin, Emby) to
        finish transcoding."""
        servers = self.servers or ([self.plex] if self.plex else [])
        if not servers:
            return not self.expired()
        announced = False
        while not self.expired():
            if now() - self._last_plex < 60 and not announced:
                return True
            self._last_plex = now()
            busy_names = []
            for srv in servers:
                if self.expired():
                    return False
                try:
                    if srv.transcoding():
                        busy_names.append(getattr(srv, "name", "Plex"))
                except Exception:
                    pass
            if self.expired():
                return False
            if not busy_names:
                if announced:
                    log.info("media server idle again, resuming")
                    (getattr(self.ctx, "live", None) or live_mod.NULL).note("")
                return True
            if not announced:
                who = " and ".join(busy_names)
                log.info("%s is transcoding; pausing deep checks and checksums", who)
                self.ctx.progress("paused", 0, 0, f"Paused while {who} is transcoding")
                announced = True
            for _ in range(60):
                if self.expired():
                    return False
                time.sleep(1)
        return False


# A file counts as new when it was modified, or a listing found it new or changed at its path (a file copied or
# moved in from another drive keeps its old modified time), within "A file counts as new for".
# A modified time over a day ahead (a wrong clock, or a program that writes odd dates) says nothing: such a file goes
# by when a listing found it. Otherwise it would be new, and never settled, for ever.
FILE_TIME_SQL = ("MAX(CASE WHEN mtime > CAST(strftime('%s', 'now') AS REAL) + 86400 THEN COALESCE(changed_at, "
                 "first_seen, 0) ELSE COALESCE(mtime, 0) END, COALESCE(changed_at, 0))")
NEW_SQL = FILE_TIME_SQL + " >= ?"
SETTLED_SQL = FILE_TIME_SQL + " < ?"         # (not changed, or found changed, lately)


def is_new_row(r, newcut: float) -> bool:
    keys = r.keys()
    changed, mtime = (r["changed_at"] if "changed_at" in keys else None) or 0, r["mtime"] or 0
    if mtime > time.time() + 86400:
        mtime = changed or (r["first_seen"] if "first_seen" in keys else None) or 0
    return max(mtime, changed) >= newcut


DAY = 86400.0
RECENT = 20 * 3600          # "today's" share: work done in runs that started this long ago or less (one night)


def level_share(items, period: float, nowt: float, done_recent: float) -> list:
    """Spread work that comes due every `period` seconds evenly over the days. items: (key, last done, cost).
    A file is eligible from half its period on; each day gets at least an even share (all costs / period),
    more when needed so that nothing goes past its due date (the earliest-due first). Returns the keys for now,
    oldest first, less what was already done recently."""
    if period <= 0 or not items:
        return []
    total = sum(c for _k, _t, c in items)
    elig = sorted((t + period, k, c) for k, t, c in items if t <= nowt - period / 2)
    need, cum = total * DAY / period, 0.0
    for due, _k, c in elig:
        cum += c
        need = max(need, cum * DAY / max(due - nowt, DAY))
    allow, used, out = need - done_recent, 0.0, []
    for _due, k, c in elig:
        if used >= allow:
            break
        out.append(k)
        used += c
    return out


def _done_recently(con, key: str) -> float:
    total = 0.0
    for (st,) in con.execute("SELECT stats FROM runs WHERE started >= ? AND imported IS NULL", (now() - RECENT,)):
        try:
            total += float((json.loads(st or "{}") or {}).get(key) or 0)
        except (TypeError, ValueError, AttributeError):
            pass
    return total


def _recheck_clause(cfg) -> str:
    """Suspect files due for another deep check (OK files are spread out: level_share)."""
    r = cfg.get("recheck", {})
    parts = []
    if r.get("suspect_days"):
        parts.append(f"(verdict='suspect' AND deep_at < {now() - 86400 * r['suspect_days']} "
                     f"AND probe_status IN ('ok','suspect'))")
    return (" OR " + " OR ".join(parts)) if parts else ""


class RunRecord:
    """This run's row in the runs table, kept up to date so a crash still leaves a trace."""

    def __init__(self, con, mode: str, kind: str | None = None):
        self.con = con
        self.t0 = now()
        self.id = con.execute("INSERT INTO runs(started,ended,mode,stats,status,updated,kind) VALUES(?,?,?,?,?,?,?)",
                              (self.t0, None, mode, "{}", "running", self.t0, kind)).lastrowid
        con.commit()
        self._last = 0.0

    def save(self, stats: dict, force: bool = False):
        if not force and now() - self._last < 15:
            return
        self._last = now()
        self.con.execute("UPDATE runs SET stats=?, updated=? WHERE id=?",
                         (json.dumps(stats, default=str), now(), self.id))
        self.con.commit()

    def finish(self, stats: dict, status: str, reason: str = "", resume_at: float | None = None):
        self.con.execute("UPDATE runs SET ended=?, stats=?, status=?, reason=?, resume_at=?, updated=? WHERE id=?",
                         (now(), json.dumps(stats, default=str), status, reason, resume_at, now(), self.id))
        self.con.commit()


def check_unbraked_runs(con, ctx: Context, current_id: int | None = None) -> int:
    """Corrupt files found by runs whose findings never went through the safety brake: runs cut short (a
    crash, a power cut) and Report-only runs. Before anything is replaced, count them and apply the brake;
    each run is counted once. For a run cut short, the files it judged corrupt are counted from the database
    too (its saved count may be behind). Returns the count."""
    rows = con.execute("SELECT id, stats, status, started, ended, updated FROM runs WHERE status != 'running' "
                       "AND imported IS NULL" + (" AND id != ?" if current_id is not None else ""),
                       (current_id,) if current_id is not None else ()).fetchall()
    total, counted = 0, []
    for r in rows:
        try:
            st = json.loads(r["stats"] or "{}")
        except ValueError:
            st = {}
        if not isinstance(st, dict) or st.get("brake_checked"):
            continue
        n = len(st.get("new_corrupt") or [])
        if r["status"] == "interrupted":
            # up to the next run's start: a run cut short could save verdicts after its last progress note
            nxt = con.execute("SELECT MIN(started) FROM runs WHERE started > ? AND imported IS NULL",
                              (r["started"],)).fetchone()[0]
            end = nxt or now()
            n = max(n, con.execute("SELECT COUNT(*) FROM files WHERE verdict='corrupt' AND "
                                   "(imported IS NULL OR imported=2) AND "
                                   f"NOT ({KNOWN_SQL}) AND "
                                   "(verdict_at BETWEEN ? AND ? "
                                   "OR deep_at BETWEEN ? AND ? OR probe_at BETWEEN ? AND ? OR hash_at BETWEEN ? AND ?)",
                                   (r["started"], end) * 4).fetchone()[0])
        total += n
        st["brake_checked"] = True
        counted.append((json.dumps(st, default=str), r["id"]))
    if counted:
        apply_brake(ctx, total)              # the brake first: if this stops here, they're counted again
        con.executemany("UPDATE runs SET stats=? WHERE id=?", counted)
        con.commit()
    return total


def mark_interrupted_runs(con) -> int:
    """Runs still marked 'running' while we hold the run lock were cut short (crash, reboot, killed)."""
    n = con.execute("UPDATE runs SET status='interrupted', ended=COALESCE(updated, started), "
                    "reason='the app was closed, crashed or the PC restarted' WHERE status='running'").rowcount
    con.commit()
    if n:
        log.warning("%d earlier run(s) were interrupted; carrying on where they left off", n)
    return n


SEASON_DIR = re.compile(r"^(season|series|specials|s\d{1,2}\b|staffel|saison|temporada)", re.I)
# the warning signs, in their default order (Settings > Checks > Deep-check order lets you change it)
RISK_DEFAULT_ORDER = ["plex", "probe_suspect", "runtime", "corrupt_neighbour", "low_bitrate", "probe_warnings",
                      "corrupt_in_show"]
# signs strong enough to count as "files with warning signs" on the dashboard
RISK_STRONG = {"plex", "probe_suspect", "runtime", "corrupt_neighbour", "low_bitrate", "probe_warnings"}
RISK_TEXT = {"requested": "you asked for it to be checked again", "plex": "your media server couldn't read it",
             "probe_suspect": "the quick check found something odd",
             "runtime": "shorter than its expected runtime", "corrupt_neighbour": "another file in its folder is corrupt",
             "low_bitrate": "much lower bitrate than the rest of its folder",
             "probe_warnings": "ffprobe printed warnings", "corrupt_in_show": "the same show has corrupt files"}


def deep_order(order) -> list[str]:
    """A usable order of the warning signs: the one given (unknown entries dropped), then any sign it
    leaves out, in the default order."""
    order = [k for k in (order if isinstance(order, list) else []) if k in RISK_DEFAULT_ORDER]
    order = list(dict.fromkeys(order))
    return order + [k for k in RISK_DEFAULT_ORDER if k not in order]


def risk_weights(order=None) -> dict[str, int]:
    """Weights that make the order strict: a file with a higher sign comes before any file without it,
    however many lower signs that one has. "You asked for it" is always first."""
    order = deep_order(order)
    n = len(order)
    w = {k: 2 ** (n - i) for i, k in enumerate(order)}
    w["requested"] = 2 ** (n + 2)
    return w


def risk_scores(con, pkeys: list[str] | None = None, order=None) -> dict[str, tuple[int, list[str]]]:
    """{pkey: (score, reasons)} from what the quick checks already know. Higher = deep-checked sooner, by
    the order of the warning signs (`order`, most important first). Files with no warning signs score 0."""
    weights = risk_weights(order)
    rows = con.execute("SELECT pkey, path, size, duration, verdict, probe_status, info, plex_flag, meta_status, "
                       "queued "
                       "FROM files").fetchall()
    def show_of(d: str) -> str | None:
        return os.path.dirname(d) if SEASON_DIR.match(os.path.basename(d)) else None

    corrupt_dirs, corrupt_shows = set(), set()
    rates: dict[str, list[float]] = {}
    for r in rows:
        d = os.path.dirname(r["pkey"])
        if r["verdict"] == "corrupt":
            corrupt_dirs.add(d)
            if show_of(d):
                corrupt_shows.add(show_of(d))
        if r["duration"] and r["duration"] > 60 and r["size"]:
            rates.setdefault(d, []).append(r["size"] / r["duration"])
    medians = {}
    for d, v in rates.items():
        if len(v) >= 3:
            v = sorted(v)
            medians[d] = v[len(v) // 2]
    want = set(pkeys) if pkeys is not None else None
    out = {}
    for r in rows:
        k = r["pkey"]
        if want is not None and k not in want:
            continue
        reasons = []
        if r["queued"] == "rechecking":
            reasons.append("requested")
        if r["plex_flag"]:
            reasons.append("plex")
        if r["probe_status"] == "suspect":
            reasons.append("probe_suspect")
        if r["meta_status"] in ("suspect", "corrupt"):
            reasons.append("runtime")
        d = os.path.dirname(k)
        if d in corrupt_dirs and r["verdict"] != "corrupt":
            reasons.append("corrupt_neighbour")
        elif show_of(d) in corrupt_shows and r["verdict"] != "corrupt":
            reasons.append("corrupt_in_show")
        med = medians.get(d)
        if med and r["duration"] and r["duration"] > 60 and r["size"] and r["size"] / r["duration"] < 0.5 * med:
            reasons.append("low_bitrate")
        try:
            if (json.loads(r["info"] or "{}").get("probe_warnings")):
                reasons.append("probe_warnings")
        except ValueError:
            pass
        out[k] = (sum(weights[x] for x in reasons), reasons)
    return out


def asked_then_new_first(con, ordered: list[str], newcut: float) -> list[str]:
    """Files you asked to re-check, then new or changed files (modified since `newcut`), then the rest; the
    order within each group (the warning signs) is kept."""
    asked = {r[0] for r in con.execute("SELECT pkey FROM files WHERE queued='rechecking'")}
    fresh = {r[0] for r in con.execute("SELECT pkey FROM files WHERE " + NEW_SQL, (newcut,))}
    return sorted(ordered, key=lambda k: (k not in asked, k not in fresh))


def risk_order(con, pkeys: list[str], mtimes: dict[str, float] | None = None, order=None) -> list[str]:
    """By the order of the warning signs; ties (including everything without warning signs) newest first."""
    scores = risk_scores(con, pkeys, order)
    if mtimes is None:
        mtimes = {r[0]: r[1] or 0 for r in con.execute("SELECT pkey, mtime FROM files")}
    return sorted(pkeys, key=lambda k: (-scores.get(k, (0, []))[0], -mtimes.get(k, 0)))


def run_checks(con, ctx: Context, budget: Budget, sample: list[str] | None = None,
               record: RunRecord | None = None, stats: dict | None = None, quick_only: bool = False,
               kinds: set | None = None, new_only: bool = False, by_stage: bool = False) -> dict:
    """Quick + deep checks in priority order until done or the budget expires. by_stage: every quick check first,
    then every deep check, then checksums (a run with no stage of its own for new files, so it never goes back
    to an earlier stage).

    When the budget expires no new checks start; in-flight ones get `grace_minutes` to finish, then
    they're abandoned (their files stay unchecked and are picked up first next time). A file is only
    ever recorded when its check completed."""
    cfg = ctx.cfg
    c = cfg["checks"]
    stats = stats if stats is not None else {}
    stats.update({"probed": 0, "deep_checked": 0, "new_corrupt": [], "new_suspect": [], "stopped_early": False,
                  "abandoned": 0, "fingerprinted": 0, "verified": 0, "bitrot": 0, "bytes_verified": 0,
                  "ok_rechecked": 0,
                  # seconds spent per kind of check (one worker's time), for average scan time
                  "time": {"probe": 0.0, "deep": 0.0, "hash": 0.0, "verify": 0.0},
                  "bytes_hashed": 0})
    newcut = now() - 86400 * c["new_file_days"]
    agecut = now() - 60 * c["min_file_age_minutes"]
    # A New files only run: no Plex-flagged or re-check files either, except the new copies that replacements are
    # waiting on (their re-check is the check that finishes the replacement).
    only_new_files = new_only
    followed = followed_copies(con) if only_new_files else []
    followed_sql = f"(queued='rechecking' AND pkey IN ({','.join('?' * len(followed))}))" if followed else "0"
    tdarr_held: set = set()                  # files Tdarr had open this run (stats get only their number)
    recheck = _recheck_clause(cfg)
    s_where, s_params = "", []
    if sample is not None:
        s_where = f" AND pkey IN ({','.join('?' * len(sample))})" if sample else " AND 0"
        s_params = list(sample)

    def q(sql, extra=()):
        return [r[0] for r in con.execute(sql + s_where + " ORDER BY (plex_flag IS NULL), mtime DESC",
                                          (*extra, *s_params))]

    def deep_queue(new_only: bool) -> list[str]:
        sql = (f"SELECT pkey FROM files WHERE ((probe_status IN ('ok','suspect') AND (deep_status IS NULL OR "
               f"(deep_status='error' AND deep_at < {now() - 6 * 3600}))){recheck})")
        params: list = []
        if new_only:
            sql += (f" AND ({NEW_SQL} OR {followed_sql})" if only_new_files else
                    f" AND ({NEW_SQL} OR plex_flag IS NOT NULL OR queued='rechecking')")
            params += [newcut, *followed]
        keys = [r[0] for r in con.execute(sql + s_where + " ORDER BY (plex_flag IS NULL), mtime DESC",
                                          (*params, *s_params))]
        ordered = risk_order(con, keys, order=c.get("deep_order"))
        if not new_only:                         # OK files due for new sample points: an even share, after the rest
            have = set(ordered)
            ordered += [k for k in ok_recheck_share() if k not in have]
        return asked_then_new_first(con, ordered, newcut) if new_only else ordered

    fp = cfg.get("fingerprint", {})
    fp_on = fp.get("enabled", True)
    verify_period = DAY * float(fp.get("verify_days") or 0)

    ok_period = DAY * float((cfg.get("recheck") or {}).get("ok_days") or 0)
    ok_share: set = set()

    def ok_recheck_share() -> list[str]:
        if ok_period <= 0:
            return []
        rows = con.execute("SELECT pkey, deep_at FROM files WHERE verdict='ok' AND deep_status='ok' AND deep_at "
                           "IS NOT NULL AND probe_status IN ('ok','suspect')" + s_where, s_params).fetchall()
        keys = level_share([(r[0], r[1], 1.0) for r in rows], ok_period, now(), _done_recently(con, "ok_rechecked"))
        ok_share.update(keys)
        return keys

    # (one that couldn't be read is tried again after 6 hours, like the other checks)
    began = now()
    readable_again = f"(hash_error IS NULL OR hash_error_at < {began - 6 * 3600} OR " \
                     f"(queued='rechecking' AND hash_error_at < {began}))"
    if not fp_on:                            # (nothing would try those again, so they say nothing any more)
        left = [r[0] for r in con.execute("SELECT pkey FROM files WHERE hash_error IS NOT NULL AND "
                                          "COALESCE(hash_again, 0)=0")]
        con.executemany("UPDATE files SET hash_error=NULL, hash_error_at=NULL WHERE pkey=?", [(k,) for k in left])
        for k in left:
            store.refresh_verdict(con, k)
        con.commit()

    turns = _LongReads(con, budget)

    def hash_queue(new_only: bool) -> list[str]:
        # what an earlier full read found stands until the file is read again, whatever the settings: first, as far as
        # that leaves time for the other checks; the rest after them
        again = q("SELECT pkey FROM files WHERE hash_again=1 AND hash_status IN ('corrupt','suspect') AND probe_status "
                  f"IS NOT NULL AND COALESCE(verdict, '')!='ignored' AND {readable_again}" +
                  (f" AND {followed_sql}" if only_new_files else ""), followed)
        if new_only and not only_new_files:
            again.sort(key=lambda k: con.execute("SELECT fresh_left FROM files WHERE pkey=?", (k,)).fetchone()[0] or 0)
            again = [k for k in again if turns.first(con.execute("SELECT * FROM files WHERE pkey=?", (k,)).fetchone())]
        if not fp_on:
            return again
        extra = (f" AND ({NEW_SQL} OR {followed_sql})", (newcut, *followed)) if new_only else ("", ())
        have = set(again)
        return again + [k for k in q(
            "SELECT pkey FROM files WHERE ((verdict='ok' AND hash IS NULL AND hash_status IS NULL) OR (hash_error IS "
            f"NOT NULL AND probe_status IN ('ok','suspect') AND verdict!='ignored')) AND {readable_again}" + extra[0], extra[1])
            if k not in have]

    def verify_queue() -> list[str]:
        if not fp_on or not fp.get("verify_days"):
            return []
        rows = con.execute("SELECT pkey, hash_at, size FROM files WHERE hash IS NOT NULL AND hash_status='ok' "
                           f"AND {readable_again}" + s_where, s_params).fetchall()
        # an even share of the library each day
        return level_share([(r[0], r[1] or 0, float(r[2] or 0)) for r in rows], verify_period, now(),
                           _done_recently(con, "bytes_verified"))

    phases = [
        ("probe", lambda: q("SELECT pkey FROM files WHERE (probe_status IS NULL OR (probe_status='error' AND "
                            f"probe_at < {now() - 6 * 3600})) AND " + (
                                f"(({SETTLED_SQL} AND {NEW_SQL}) OR {followed_sql})" if only_new_files else
                                f"(queued='rechecking' OR ({SETTLED_SQL} AND ({NEW_SQL} OR plex_flag IS NOT NULL)))"),
                            (agecut, newcut, *followed)), True),
        ("deep", lambda: deep_queue(True), True),
        ("hash", lambda: hash_queue(True), True),
        ("probe", lambda: q("SELECT pkey FROM files WHERE (probe_status IS NULL OR (probe_status='error' AND "
                            f"probe_at < {now() - 6 * 3600})) AND {SETTLED_SQL} AND NOT ({NEW_SQL}) "
                            "AND plex_flag IS NULL", (agecut, newcut)), False),
        ("deep", lambda: deep_queue(False), False),
        ("verify", verify_queue, False),
        ("hash", lambda: hash_queue(False), False),
    ]
    if quick_only:
        kinds = {"probe"}
    if kinds:
        phases = [p for p in phases if p[0] in kinds]
    if new_only:                                 # New files only: the new and changed files, none of the backlog
        phases = [p for p in phases if p[2]]
    if by_stage:
        order = {"probe": 0, "deep": 1, "hash": 2, "verify": 2}
        phases.sort(key=lambda p: order[p[0]])   # (stable: new files still before the rest in each)
    sched = ctx.settings.get("schedule") or {}

    def in_active_hours() -> bool:
        """Checksums read at normal disk priority during FrameMedic active hours, in the background otherwise
        (and always without an end time: the hours would then be the whole day)."""
        try:
            start, end = sched.get("start_at"), sched.get("end_at")
            return bool(start and end and start != end) and active_hours.in_window(dt.datetime.now(), start, end)
        except Exception:                        # noqa: BLE001 - (can't tell: the gentler way)
            return False
    restored = store.restored_ids(con)

    def checked(check, path, checksum, *a, **kw) -> dict:
        """The check, and for what may be damaged whether it's a file you restored (its own fingerprint says).
        checksum: the file's checksum from before, if any (one that finds zeros or a change has no status yet)."""
        res = check(path, *a, **kw)
        if restored and (res.get("status") == "corrupt" or (checksum and "hash" in res and res["hash"] != checksum)):
            res["restored"] = quick_id(path) in restored
        return res
    workers = max(1, int(cfg["schedule"]["workers"]))
    grace = 60 * float(cfg["schedule"].get("grace_minutes", 3))
    live = getattr(ctx, "live", None) or live_mod.NULL
    pool = cf.ThreadPoolExecutor(max_workers=workers)
    try:
        for task, get_keys, new_only in phases:
            keys = get_keys()
            if not keys:
                continue
            label = {"probe": "Quick check", "deep": "Deep check", "hash": "Checksums",
                     "verify": "Verifying checksums"}[task] + (" (new files)" if new_only else "")
            log.info("phase: %s %s files: %d", task, "new/flagged" if new_only else "backlog", len(keys))
            live.check_stage(task, new_only)
            live.step(label, 0, len(keys))
            it = iter(keys)
            running: dict = {}
            started_at: dict = {}
            wall_at: dict = {}              # when each check started, by the clock (for the window)
            done_count = 0
            exhausted = False
            stop_since = None
            ctx.progress(label, 0, len(keys), "")
            while True:
                while not exhausted and len(running) < workers:
                    if budget.expired() or (task in ("deep", "hash", "verify") and not budget.wait_if_plex_busy()):
                        stats["stopped_early"] = True
                        exhausted = True
                        break
                    k = next(it, None)
                    if k is None:
                        exhausted = True
                        break
                    r = con.execute("SELECT * FROM files WHERE pkey=?", (k,)).fetchone()
                    if not r or not os.path.exists(r["path"]):
                        continue
                    if key_of(r["path"]) in tdarr_busy(ctx):      # Tdarr has it open: checked when it's done
                        tdarr_held.add(k)                          # (each file once, whatever the check)
                        stats["tdarr_busy"] = len(tdarr_held)
                        continue
                    if task == "probe":
                        fut = pool.submit(checked, functools.partial(checks.probe, cfg), r["path"], None)
                    elif task in ("hash", "verify"):
                        fut = pool.submit(checked, functools.partial(checks.full_read, cfg), r["path"], r["hash"],
                                          r["duration"] or 0, json.loads(r["info"] or "{}"),
                                          background=not in_active_hours())
                    else:
                        fut = pool.submit(checked, functools.partial(_deep_check_of_this_file, cfg), r["path"],
                                          None, r["duration"] or 0, json.loads(r["info"] or "{}"), is_new_row(r, newcut),
                                          *_found_at(r))
                    running[fut] = r
                    started_at[fut] = time.monotonic()
                    wall_at[fut] = time.time()
                if not running:
                    break
                live.active([(r["path"], wall_at.get(f, 0.0)) for f, r in running.items()])
                live.heartbeat()
                # also notice the deadline while every worker is busy (no free slot to try)
                if not stats["stopped_early"] and budget.expired():
                    stats["stopped_early"] = True
                    exhausted = True
                if stats["stopped_early"]:
                    stop_since = stop_since or now()
                    if not ctx.stop_now.is_set() and stop_now_requested():
                        log.info("stop now requested from the FrameMedic window or tray")
                        ctx.stop_now.set()
                    if ctx.stop_now.is_set():
                        live.stopping(f"Abandoning {len(running)} check(s) in progress", now=True)
                    if not proc.ABORT.is_set() and (now() - stop_since >= grace or ctx.stop_now.is_set()):
                        log.info("abandoning %d check(s) still in progress; those files stay unchecked", len(running))
                        proc.ABORT.set()
                    ctx.progress("stopping", 0, 0, f"Finishing {len(running)} check(s) in progress")
                finished, _ = cf.wait(running, timeout=2, return_when=cf.FIRST_COMPLETED)
                found_new = False
                for fut in finished:
                    r = running.pop(fut)
                    wall_at.pop(fut, None)
                    elapsed = time.monotonic() - started_at.pop(fut, time.monotonic())
                    k = r["pkey"]
                    try:
                        res = fut.result()
                    except proc.Aborted:
                        stats["abandoned"] += 1         # not recorded: stays unchecked
                        if task == "hash" and new_only and r["hash_again"]:
                            turns.cut_off(k, budget)
                        continue
                    except Exception as e:
                        res = {"status": "error", "detail": f"check failed: {e}"}
                    stats["time"][task] += elapsed
                    if task == "hash":
                        turns.used(k)
                    if task in ("hash", "verify") and "hash" in res:
                        stats["bytes_hashed"] += res.get("size", 0)
                        yours = res.get("restored")
                        res = _apply_fingerprint(con, r, res, fp)
                        if yours is not None:            # (not compared: what was noted before stays)
                            res["restored"] = yours
                        stats["fingerprinted" if task == "hash" else "verified"] += 1
                        if task == "verify":
                            stats["bytes_verified"] += res.get("size", 0) or r["size"] or 0
                        stats["bitrot"] += res.get("bitrot", 0)
                    elif task in ("hash", "verify"):
                        # not read to the end: said on the file, never a verdict of damage, tried again later
                        if os.path.exists(r["path"]):
                            con.execute("UPDATE files SET hash_error=?, hash_error_at=? WHERE pkey=?",
                                        (res["detail"], now(), k))
                            log.warning("checksum not taken: %s: %s", r["path"], res["detail"])
                    elif task == "probe":
                        # an imported row that fails a quick check here has a result of its own (2): it's not
                        # queued again; only a deep check made here clears the mark completely
                        con.execute("UPDATE files SET probe_at=?, probe_status=?, probe_detail=?, duration=?, info=?, "
                                    "imported=CASE WHEN imported=1 AND ?='corrupt' THEN 2 ELSE imported END "
                                    "WHERE pkey=?", (now(), res["status"], res["detail"], res.get("duration"),
                                                     json.dumps(res.get("info") or {}), res["status"], k))
                        stats["probed"] += 1
                    else:
                        t_here = now()
                        seq = store.next_seq(con)
                        # (a check that couldn't read the file says nothing about the places kept from the last one)
                        con.execute("UPDATE files SET deep_at=?, deep_status=?, deep_detail=?, deep_errors=?, "
                                    "deep_bad=COALESCE(?, deep_bad), imported=NULL, "
                                    "local_deep_at=?, local_deep_qid=?, local_deep_seq=?, local_deep_proof=?, "
                                    "local_deep_fid=? WHERE pkey=?",
                                    (t_here, res["status"], res["detail"], res.get("errors"),
                                     json.dumps(res["bad_at"]) if "bad_at" in res else None, t_here, res.get("qid"),
                                     seq, store.check_proof(seq, res.get("qid"), res["status"]) if res.get("qid")
                                     else None, _file_id(r["path"]) if res.get("qid") else None, k))
                        stats["deep_checked"] += 1
                        if k in ok_share:
                            stats["ok_rechecked"] += 1
                    before = r["verdict"]
                    v = store.refresh_verdict(con, k)
                    if v == "corrupt" and "restored" in res:
                        store.note_restored(con, k, res["restored"])
                    # what an earlier full read found, and no other check here: it counts once it's read again
                    standing = r["hash_again"] and r["hash_status"] == v and \
                        v not in (r["probe_status"], r["deep_status"])
                    # (as bad or worse before the re-check that's going on now)
                    known = r["verdict_before"] in ((v,) if v == "corrupt" else (v, "corrupt")) and (
                        r["queued"] == "rechecking" or (r["hash_again"] and r["hash_status"] in ("corrupt", "suspect")))
                    # (a failure is news once, not each time it's tried again)
                    failed = res["status"] == "error" and not (
                        r["hash_error"] if task in ("hash", "verify") else r[task + "_status"] == "error")
                    if known:
                        if res["status"] == v == "corrupt":
                            log.warning("STILL CORRUPT after a re-check [%s] %s: %s", task, r["path"],
                                        res.get("detail", ""))
                        elif failed and task in ("probe", "deep"):
                            log.warning("the re-check failed [%s] %s: %s", task, r["path"], res.get("detail", ""))
                    elif standing and (r["path"] in stats["new_" + v] or (
                            res["status"] != v and not (failed and v == "suspect"))):
                        pass
                    elif (v != before or standing) and v in ("corrupt", "suspect"):
                        stats["new_" + v].append(r["path"])
                        found_new = True
                        why = res.get("detail") if res["status"] in ((v, "error") if v == "suspect" else (v,)) else ""
                        if not why:                     # (something else made it so: a media server, your mark)
                            from . import reports
                            why = reports.problem_text(con.execute("SELECT * FROM files WHERE pkey=?", (k,)).fetchone())
                        log.warning("%s [%s] %s: %s", v.upper(), task, r["path"], why)
                    done_count += 1
                    if record:
                        record.save(stats)
                    if not stats["stopped_early"]:
                        ctx.progress(label, done_count, len(keys), os.path.basename(r["path"]))
                    if done_count % (500 if task in ("probe", "hash", "verify") else 100) == 0:
                        log.info("  %s: %d/%d done", task, done_count, len(keys))
                if record and found_new:
                    record.save(stats, force=True)   # new findings and the run's count of them, saved together
                con.commit()        # saved before waiting again: the window is never kept waiting by a run
            turns.give_back()
            con.commit()
            live.checks_over()
            if stats["stopped_early"]:
                log.info({"user": "stopped by user", "hours": "end of FrameMedic active hours reached",
                          "time": "time limit reached"}.get(budget.reason, "stopping") + "; progress saved")
                break
    except BaseException:
        con.rollback()            # an unfinished batch is never saved without the run's count of its findings
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    con.commit()
    return stats


def _found_at(f) -> list:
    """[the places where the deep check found damage], or [] when it found none."""
    keys = f.keys() if hasattr(f, "keys") else f
    places = json.loads((f["deep_bad"] if "deep_bad" in keys else None) or "[]")
    return [places] if places else []


def _apply_fingerprint(con, r, res: dict, fp: dict) -> dict:
    """Record a checksum result: a new baseline, a successful re-verification, or a mismatch."""
    k = r["pkey"]
    if res["size"] != r["size"] or res["changed_at"] is None or abs(res["changed_at"] - (r["mtime"] or 0)) > 1:
        return {"status": "ok", "detail": ""}       # modified since the listing: the next one resets it
    if r["hash_error"] or r["hash_again"]:
        con.execute("UPDATE files SET hash_error=NULL, hash_error_at=NULL, hash_again=NULL WHERE pkey=?", (k,))
    st, detail = res["status"], res["detail"]
    same = r["hash"] is None or res["hash"] == r["hash"]
    # (when it was last fine: also after a re-check, which clears the date but not what was found)
    said = re.search(r" \(last verified [^)]*\)", r["hash_detail"] or "")
    when = said.group(0) if said else (
        f" (last verified {fmt_ts(r['hash_at'])})" if r["hash_at"] and r["hash_status"] == "ok" else "")
    changed = f"checksum changed{when} although the file wasn't modified: silent corruption (bitrot)"
    if st == "corrupt":
        if not same:                                # (it was whole once: the download isn't to blame)
            detail = detail.replace(checks.NEVER_WRITTEN, "") + "; " + changed
            log.error("BITROT %s: %s", r["path"], detail)
        con.execute("UPDATE files SET hash_status='corrupt', hash_detail=?, hash_at=?, hash_seen=? WHERE pkey=?",
                    (detail, now(), None if same else res["hash"], k))
        return {"status": "corrupt", "detail": detail, "bitrot": 0 if same else 1}
    if same:
        con.execute("UPDATE files SET hash=?, hash_at=?, hash_status=?, hash_detail=? WHERE pkey=?",
                    (res["hash"], now(), st, detail or None, k))
        return {"status": st, "detail": detail}
    level = "corrupt" if fp.get("changed_verdict") == "corrupt" else "suspect"
    con.execute("UPDATE files SET hash_status=?, hash_detail=?, hash_at=?, hash_seen=? WHERE pkey=?",
                (level, changed, now(), res["hash"], k))
    log.error("BITROT %s: %s", r["path"], changed)
    return {"status": level, "detail": changed, "bitrot": 1}


# ---------------------------------------------------------------------------- replacement

def quarantine_path_for(cfg, path: str, stamp: str) -> str:
    """Where a file goes in quarantine. "drive": a folder at the top of the file's own drive (a move is
    instant). "folder": one folder the user chose, with the original drive kept in the path."""
    rc = cfg["replace"]
    drive, rest = os.path.splitdrive(path)
    rest = rest.lstrip("\\/")
    if rc.get("quarantine_location") == "folder" and rc.get("quarantine_folder"):
        label = (drive.rstrip(":").replace("\\", "").replace("/", "_") or "other")
        return os.path.join(rc["quarantine_folder"], stamp, label, rest)
    base = drive + os.sep if drive else os.path.dirname(path)
    return os.path.join(base, rc["quarantine_dirname"], stamp, rest)


def quarantine_dirs(cfg) -> list[str]:
    rc = cfg["replace"]
    out = [os.path.join(d + os.sep, rc["quarantine_dirname"])
           for d in {os.path.splitdrive(r)[0] for r in cfg["general"]["roots"]} if d]
    if rc.get("quarantine_location") == "folder" and rc.get("quarantine_folder"):
        out.append(rc["quarantine_folder"])
    return out


QUARANTINE_MARK = ".framemedic-quarantine"


class SourceNotRemoved(OSError):
    """The copy reached quarantine but the original is still in the library. identical: the original is
    unchanged (so the quarantine copy is just a duplicate)."""

    def __init__(self, msg: str, identical: bool):
        super().__init__(msg)
        self.identical = identical


def mark_quarantine_dir(cfg, qpath: str) -> None:
    """Create the folders a quarantined file goes in, marking the quarantine folder and its dated folder as
    FrameMedic's: scans skip marked folders, and tidying up only touches marked ones."""
    norm = os.path.normcase(os.path.abspath(qpath))
    for qd in quarantine_dirs(cfg):
        base = os.path.normcase(os.path.abspath(qd))
        if not norm.startswith(base + os.sep):
            continue
        parts = os.path.relpath(qpath, qd).split(os.sep)
        top = os.path.join(*parts[:2]) if parts[0] == "junk" and len(parts) > 2 else parts[0]
        for d in (qd, os.path.join(qd, top)):
            os.makedirs(d, exist_ok=True)
            m = os.path.join(d, QUARANTINE_MARK)
            if not os.path.exists(m):
                with open(m, "w", encoding="utf-8") as fh:
                    fh.write("FrameMedic quarantine. Restore files from FrameMedic's Replacements page.\n")
        break
    os.makedirs(os.path.dirname(qpath), exist_ok=True)


def safe_move(src: str, dst: str, expect_qid: str | None = None, expect: tuple | None = None) -> None:
    """Move a file, never overwriting anything. On the same drive it's a rename. Across drives the copy is
    written under a temporary name and its size checked, then published (failing if something appeared
    at the destination meanwhile), and the original is removed only if it's unchanged.
    Raises SourceNotRemoved if the copy was published but the original is still there."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst):
        raise FileExistsError(f"already exists: {dst}")
    if os.name == "nt":
        return _move_held(src, dst, expect_qid, expect)
    try:
        os.rename(src, dst)                   # Windows never overwrites with rename
        return
    except OSError as e:
        if getattr(e, "winerror", None) != 17 and e.errno != 18:      # ERROR_NOT_SAME_DEVICE / EXDEV
            raise
    import shutil
    before = os.stat(src)
    tmp = f"{dst}.{os.getpid()}.partial"
    try:
        shutil.copy2(src, tmp)
        if os.path.getsize(tmp) != before.st_size:
            raise OSError(f"the copy to {dst} came out the wrong size")
        os.rename(tmp, dst)                   # fails if something appeared at dst during the copy
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    try:
        after = os.stat(src)
    except FileNotFoundError:
        return                                # the original went away meanwhile: the copy is all there is
    except OSError as e:
        raise SourceNotRemoved(f"couldn't confirm {src} is unchanged ({e.strerror}); both copies were kept", False) from None
    if after.st_size != before.st_size or abs(after.st_mtime - before.st_mtime) > 1:
        raise SourceNotRemoved(f"{src} changed while it was being copied; both copies were kept", False)
    try:
        os.remove(src)
    except OSError as e:
        raise SourceNotRemoved(f"copied to quarantine, but {src} couldn't be removed ({e.strerror})", True) from None


def _move_held(src: str, dst: str, expect_qid: str | None = None, expect: tuple | None = None) -> None:
    """Windows: the original is opened once and held (nobody can write to, rename, replace or delete it; a link
    is refused, never followed), checked through that hold against what was checked or listed (expect_qid: its
    fingerprint; expect: (size, mtime, file ID) as listed), then moved through the same hold: renamed on the
    same drive; across drives copied (its extra data streams too), the copy checked against it and published
    without replacing anything, and exactly the held file deleted."""
    from . import winfile
    from .util import quick_id_of
    with winfile.Handle(src, winfile.GENERIC_READ | winfile.DELETE, winfile.SHARE_READ) as f:
        ident = f.identity()
        if expect is not None and (ident[2] != expect[0] or abs(ident[3] / 1e9 - (expect[1] or 0)) > 1e-3
                                   or (len(expect) > 2 and expect[2] and str(ident[1]) != str(expect[2]))):
            raise OSError("it isn't the file that was listed, so it wasn't moved")
        if expect_qid and quick_id_of(ident[2], f.read_at) != expect_qid:
            raise OSError("it isn't the file that was checked, so it wasn't moved")
        try:
            f.rename(dst, replace=False)      # the same drive: one step, never over a file
            return
        except OSError as e:
            if getattr(e, "winerror", None) != 17 and getattr(e, "errno", None) not in (17, 18):
                raise                          # 17: not the same drive (copied below); anything else stops it
        streams = winfile.named_streams(src)
        tmp = f"{dst}.{os.getpid()}.partial"
        held = []
        try:
            digests = {}
            for name, _size in streams:       # extra data (such as where a download came from): held so nobody can
                sname = name[:-len(":$DATA")] if name.endswith(":$DATA") else name      # change it until it's gone
                h = winfile.Handle(src + sname, winfile.GENERIC_READ, winfile.SHARE_READ | winfile.SHARE_DELETE,
                                   no_links=False)
                held.append(h)
                digests[name] = h.sha256()
            # Windows' own copy, as copying did before: the data, every stream, attributes (such as hidden),
            # extended attributes and times; never over a file
            try:
                winfile.copy_file(src, tmp)
                if os.path.getsize(tmp) != ident[2] or quick_id(tmp) != quick_id_of(ident[2], f.read_at):
                    raise OSError(f"the copy to {dst} didn't match the original")
                # every stream arrived, whole: the copy's list matches the original's, and each one reads back the same
                if sorted(winfile.named_streams(tmp)) != sorted(streams):
                    raise OSError(f"the copy to {dst} couldn't keep all of the original's data")
                for name, want in digests.items():
                    sname = name[:-len(":$DATA")] if name.endswith(":$DATA") else name
                    with open(tmp + sname, "rb") as back:
                        if hashlib.file_digest(back, "sha256").hexdigest() != want:
                            raise OSError(f"the copy to {dst} couldn't keep all of the original's data")
                try:
                    os.utime(tmp, ns=(os.fstat(f.fd).st_atime_ns, ident[3]))
                except OSError:
                    pass                      # Windows' copy keeps the times already
                os.rename(tmp, dst)           # fails if something appeared at dst during the copy
            except BaseException:
                winfile.remove_copy(tmp)
                raise
            # the original once more, just before it's removed (as before): still the file that was copied
            try:
                same = tuple(f.identity()) == tuple(ident) and sorted(winfile.named_streams(src)) == sorted(streams)
            except OSError:
                same = False
            if not same:
                raise SourceNotRemoved(f"{src} changed while it was being copied; both copies were kept", False)
            try:
                f.delete()                    # exactly the file that was copied
            except OSError as e:
                raise SourceNotRemoved(f"copied to quarantine, but {src} couldn't be removed ({e.strerror or e})",
                                       True) from None
        finally:
            for h in held:
                h.close()


def _drives_checked_ago(con) -> float:
    """Seconds since the last saved drive check (never, or saved with a clock that was ahead: infinity)."""
    try:
        at = smart.last_check(con)
    except Exception:                        # noqa: BLE001 - (can't tell: check again)
        return float("inf")
    ago = now() - at if at else -1
    return ago if ago >= 0 else float("inf")


def _failing_drive(con, ctx) -> list:
    """Disks reported failing (the last saved scan and this run's), when replacements pause for them."""
    sc = ctx.cfg.get("smart") or {}
    if not (sc.get("enabled") and sc.get("pause_replacements_if_failing")):
        return []
    return [d for d in list(smart.latest(con)) + list(getattr(ctx, "fresh_disks", None) or [])
            if isinstance(d, dict) and d.get("status") == "failing"]


def _path_not_free(p: str) -> str:
    """Why Sonarr/Radarr must not be asked to delete its record now: a file at the original path, or a path
    that can't be checked; "" only when it's certainly empty."""
    try:
        os.stat(p)
    except FileNotFoundError:
        return ""
    except OSError:
        return "the original path couldn't be checked"
    return "a file appeared at the original path"


def _move_incomplete(con, aid: int, qpath: str, e: SourceNotRemoved) -> dict:
    """The copy reached quarantine but the original is still in the library."""
    if e.identical:
        try:
            os.remove(qpath)                  # just a duplicate of the file still in the library
        except OSError:
            pass
        else:
            con.execute("UPDATE actions SET status='rolled_back', note=?, updated=? WHERE id=?",
                        (f"couldn't move it ({e}); nothing was changed", now(), aid))
            con.commit()
            return {"outcome": "error", "note": f"couldn't move it; nothing was changed ({e})"}
    con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                (f"{e}. The copy in quarantine is listed here; nothing was deleted.", now(), aid))
    con.commit()
    return {"outcome": "error", "note": str(e)}


def log_deletion(path: str, why: str) -> None:
    """Every permanent deletion goes in deletions.log (and the activity log), in plain words."""
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  DELETED  {path}  ({why})"
    log.warning("DELETED %s (%s)", path, why)
    try:
        with open(os.path.join(paths.log_dir(), "deletions.log"), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _location_reachable(p: str) -> bool:
    """Whether the drive (or network share) a path is on can be reached right now."""
    drive = os.path.splitdrive(p)[0]
    root = drive + os.sep if drive else os.path.dirname(p)
    return bool(root) and os.path.exists(root)


def _there(p: str, away: set) -> bool:
    """Whether a file in quarantine can be found right now. One that can't isn't called gone: its drive can be offline,
    another disk can have its place, a disk of a pool can be missing... away: the drives and shares found offline so far.
    They aren't asked again: it can take seconds each time."""
    drive = os.path.splitdrive(p)[0].lower()
    if drive in away:
        return False
    if os.path.exists(p):
        return True
    if not _location_reachable(p):
        away.add(drive)
    return False


def quarantine_unseen(rows) -> set[int]:
    """The ids of these actions whose file in quarantine can't be found right now (see _there)."""
    away: set = set()
    return {a["id"] for a in rows if a["quarantine_path"] and not _there(a["quarantine_path"], away)}


# the files of interrupted replacements that aren't settled yet: every Auto-replace scan tries to put them back
ON_ITS_WAY_SQL = "SELECT pkey FROM actions WHERE status='in_progress' AND imported IS NULL AND pkey IS NOT NULL"


def _library_away(con, cfg, a, empty: bool = True) -> bool:
    """Whether the library folder this file came from isn't there right now: putting the file back would make it anew,
    on whatever disk has its place. empty: one that lost all its other files counts too (a share whose disk isn't
    mounted, as for a scan's listing)."""
    k = key_of(a["path"])
    roots = [r for r in cfg["general"]["roots"] if k.startswith(key_of(r).rstrip("\\/") + os.sep)]
    if not roots:                             # (no library of yours any more: only where its own folder still is)
        return not os.path.isdir(os.path.dirname(a["path"]))
    root = max(roots, key=len)
    try:
        with os.scandir(root) as it:
            if not empty or next(it, None) is not None:
                return False
    except OSError:
        return True
    return con.execute(f"SELECT 1 FROM files WHERE root=? AND pkey<>? AND pkey NOT IN ({ON_ITS_WAY_SQL})",
                       (root, k)).fetchone() is not None


def _put_back(con, a, note_ok: str, cfg: dict) -> str:
    """Move a quarantined original back where it was: "rolled_back". If something already exists at the original
    path (a new copy arrived), keep the original in quarantine, visible and restorable: "kept". "unknown": it can't be
    done or decided now (a drive is offline, the file is in use...). The next run tries again, for a week. Then it's "kept":
    listed under Needs attention, and yours."""
    q, orig = a["quarantine_path"], a["path"]
    keys = a.keys() if hasattr(a, "keys") else a
    recorded = a["quarantine_qid"] if "quarantine_qid" in keys else None

    def settled(status: str, what: str = "") -> str:
        con.execute("UPDATE actions SET status=?, note=?, updated=? WHERE id=?", (status, note_ok + what, now(), a["id"]))
        return "rolled_back" if status == "rolled_back" else "kept"

    def in_place(what: str = "") -> str:
        """The original is where it was. One you asked to restore is left alone from now on, like any file you restored."""
        asked = con.execute("SELECT restore_asked FROM actions WHERE id=?", (a["id"],)).fetchone()      # (as it is now)
        if asked and asked[0]:
            _forget_replace_mark(con, a)
            settled("restored", "; it's back in its place, as you asked")
            return "rolled_back"
        return settled("rolled_back", what)

    def later(why: str) -> str:
        r = con.execute("SELECT wait_since FROM actions WHERE id=? AND wait_kind='back'", (a["id"],)).fetchone()
        since = r[0] if r and r[0] else now()
        if now() - since > 7 * DAY:
            return settled("needs_attention", f"; {why}. FrameMedic tried for a week. Use Restore once that's solved, or "
                                              "Ready to delete")
        con.execute("UPDATE actions SET note=?, wait_kind='back', wait_since=?, updated=? WHERE id=?",
                    (f"{note_ok}; {why}. Looked at again next run", since, now(), a["id"]))
        return "unknown"
    if q and os.path.exists(orig):
        import re
        folder, base = os.path.split(q)
        own = re.compile(re.escape(base) + r"(\.\d+)?\.partial")       # FrameMedic's exact temporary names
        try:
            leftovers = [n for n in os.listdir(folder) if own.fullmatch(n)]
        except OSError:
            leftovers = []
        for n in leftovers:                   # a copy cut off part-way; the original is still in place
            try:
                os.remove(os.path.join(folder, n))
            except OSError:
                pass
    if not q or not os.path.exists(q):
        # nothing is decided while the quarantine folder's drive can't be reached, or the library
        if q and not _location_reachable(q):
            return later("its copy in quarantine can't be reached right now (a drive offline?)")
        if not os.path.exists(orig) and _library_away(con, cfg, a):
            return later("its library folder can't be reached right now, or it's empty (a drive offline?)")
        if os.path.exists(orig):
            # nothing is in quarantine: the original is in place, or a changed one that was never moved. (Unless it was, or
            # its quarantine folder can't be seen: then a file that isn't the original is a new copy)
            if recorded and (a["stage"] == "quarantined" or
                             q and a["stage"] == "quarantining" and not os.path.isdir(os.path.dirname(q))):
                qid = quick_id(orig)
                if qid is None:
                    return later("the file at its place can't be read right now (another program may have it open)")
                if qid != recorded:
                    return settled("needs_attention", "; a file is at its place, but not the original, and that can't be found "
                                                      "in quarantine: check it")
            return in_place()
        if not q or (a["stage"] or "start") == "start":
            return settled("rolled_back", "; the original is no longer there")       # (nothing had been moved yet)
        return settled("needs_attention", "; neither the original nor its copy in quarantine can be found: check it")
    if os.path.exists(orig) and (a["stage"] or "") in ("start", "quarantining"):
        # the move was cut off after copying: the copy in quarantine is probably a duplicate, but a rollback
        # never deletes anything; both are kept and listed, and Ready to delete is yours
        return settled("needs_attention", "; the original is still in the library and a copy is in quarantine (probably a "
                                          "duplicate): check it, then use Ready to delete")
    if os.path.exists(orig):
        return settled("needs_attention", "; a file already exists at the original path, so the original copy stays in "
                                          "quarantine (restore it from the Replacements page if you want it back)")
    if _library_away(con, cfg, a):
        return later("it's still in quarantine, because its library folder can't be reached right now, or it's empty (a "
                     "drive offline?)")
    qid = quick_id(q)
    if recorded and qid is None:
        return later("it's still in quarantine, because it can't be read right now (another program may have it open)")
    if not recorded or qid != recorded:
        # the file at the quarantine path isn't confirmed to be the one FrameMedic moved there: nothing is moved
        return settled("needs_attention", "; the file in quarantine couldn't be confirmed as the one FrameMedic moved, so "
                                          "nothing was moved back: check it")
    try:
        safe_move(q, orig, expect_qid=recorded)      # through its hold: exactly the file FrameMedic moved
    except SourceNotRemoved:
        return settled("needs_attention", "; the file was put back, but its copy in quarantine couldn't be removed: check "
                                          "it, then use Ready to delete")
    except OSError as e:                             # (one file that can't go back must never end a scan)
        log.warning("replacement #%d: couldn't put %s back yet: %s", a["id"], orig, e)
        return later(f"it's still in quarantine, because it couldn't be put back ({e.strerror or e})")
    return in_place("; file put back")


def _forget_replace_mark(con, a) -> None:
    """An earlier "Replace on next run" for a file you restored is withdrawn."""
    r = con.execute("SELECT user_override FROM files WHERE pkey=?", (a["pkey"],)).fetchone()
    if r and r["user_override"] == "replace":
        store.set_override(con, a["pkey"], None)


def _record_still_there(arr, a) -> bool | None:
    """After an uncertain delete: does Sonarr/Radarr still have the original file's record (by its id)?
    None = can't tell."""
    try:
        if a["file_id"] and hasattr(arr, "file_record"):
            return arr.file_record(a["file_id"]) is not None
        p = arr.current_file(a["parent_id"], json.loads(a["item_ids"] or "[]"))
        return bool(p) and key_of(p) == key_of(a["path"])
    except Exception:          # noqa: BLE001 - any failure here means "can't tell", never "deleted"
        return None


def _definite_refusal(e: ApiError) -> bool:
    """The server answered and certainly didn't act (a 4xx other than timeout/rate limit/not found).
    A 5xx, a 404 or no answer at all may hide a delete that went through."""
    return e.status is not None and 400 <= e.status < 500 and e.status not in (404, 408, 429)


def recover_interrupted_replacements(con, ctx: Context) -> int:
    """Replacements cut short by a crash, a reboot or a lost answer from Sonarr/Radarr. Before the delete
    was sent: put the file back. If the delete may have happened: ask Sonarr/Radarr; if it can't say,
    keep the file in quarantine and flag it. After the delete: finish (re-monitor + search)."""
    n = 0
    for a in con.execute("SELECT * FROM actions WHERE status='in_progress' AND imported IS NULL").fetchall():
        con.commit()                          # (what was done with the one before is saved, whatever happens now)
        n += 1
        stage = a["stage"] or "start"
        if (a["item_key"] or "").startswith("hold:"):
            q = a["quarantine_path"]
            if q and os.path.exists(q) and not os.path.exists(a["path"]) and not _library_away(con, ctx.cfg, a) \
                    and a["quarantine_qid"] and quick_id(q) == a["quarantine_qid"]:   # the very file that was being moved
                con.execute("UPDATE actions SET status='held', stage='held', note=?, updated=? WHERE id=?",
                            ("held in quarantine: no Sonarr/Radarr to replace it (finished after an interruption)",
                             now(), a["id"]))
                con.execute("DELETE FROM files WHERE pkey=?", (a["pkey"],))
            else:
                _put_back(con, a, "interrupted while moving it to quarantine", ctx.cfg)
            continue
        arr = ctx.arrs.get(a["service"])
        if stage == "deleting":
            still = _record_still_there(arr, a) if arr else None
            if still is None:
                con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                            ("interrupted while Sonarr/Radarr was deleting its record; couldn't confirm what "
                             "happened, so the file is kept in quarantine", now(), a["id"]))
                log.warning("replacement #%d: outcome of the delete unknown - kept in quarantine", a["id"])
                continue
            if still:                         # the delete may still be on its way: don't put anything back
                con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                            ("interrupted while Sonarr/Radarr was deleting its record, and it still lists the file; "
                             "the original stays in quarantine until you check", now(), a["id"]))
                continue
            stage = "deleted"
        if stage in ("start", "quarantining", "quarantined"):
            r = _put_back(con, a, "interrupted before Sonarr/Radarr deleted its record", ctx.cfg)
            log.warning("replacement #%d was interrupted (%s) - %s", a["id"], stage,
                        {"rolled_back": "rolled back", "unknown": "it can't be put back right now; looked at again "
                         "next run"}.get(r, "original kept in quarantine"))
            continue
        ids = json.loads(a["item_ids"] or "[]")
        try:
            if not arr:
                raise ApiError("no working connection")
            arr.ensure_monitored(ids)
            arr.search(ids)
            con.execute("UPDATE actions SET status='pending', stage='searched', note=COALESCE(note,'')||?, "
                        "updated=? WHERE id=?", ("; finished after an interruption", now(), a["id"]))
            con.execute("DELETE FROM files WHERE pkey=?", (a["pkey"],))
            log.warning("replacement #%d was interrupted after the delete - search started now", a["id"])
        except ApiError as e:
            con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                        (f"interrupted after the delete and the search couldn't be started: {e}. Search for it in "
                         "Sonarr/Radarr: a new download is followed", now(), a["id"]))
    con.commit()
    return n


def _under_a_library(cfg, p) -> bool:
    """p is inside one of your library folders as written: decided from the text alone, nothing on disk or the
    network is touched. A path a server named is checked this way before anything opens it (a share it names
    could be on any computer, and opening one signs in to it with your Windows account)."""
    if not isinstance(p, str) or not os.path.isabs(p):
        return False
    k = key_of(p)
    return any(k.startswith(key_of(r).rstrip("\\/") + os.sep) for r in cfg["general"]["roots"])


def _in_library(ctx, p) -> bool:
    """p is an existing file inside one of your library folders (a path Sonarr/Radarr named is only taken as a
    file of yours once it's really there). The folder is checked first, from the text alone."""
    return _under_a_library(ctx.cfg, p) and os.path.isfile(p)


def _shares_key(text: str) -> bool:
    from .clients import shares_saved_key
    return shares_saved_key(text, strict=True)      # a path from a reply, to be stored: short values count too


def _root_no(cfg, root) -> int:
    """A library folder's number (1, 2, ... in the order they're listed), for messages."""
    roots = list(cfg["general"]["roots"])
    return roots.index(root) + 1 if root in roots else 0


def _root_label(root: str) -> str:
    """A library folder as written in messages: its path, unless it looks like it holds part of a saved key."""
    from .clients import shares_saved_key
    return "a library folder (check its path under Connections)" if shares_saved_key(root) else root


def _in_quarantine(ctx, a, p: str) -> bool:
    """`p` is this action's quarantined original, or inside a quarantine folder: never a replacement."""
    if a["quarantine_path"] and key_of(p) == key_of(a["quarantine_path"]):
        return True
    try:
        return settings_mod.in_quarantine(ctx.cfg, p)
    except (OSError, KeyError, TypeError, ValueError):
        return False


def _unreachable(e: Exception) -> bool:
    """The server didn't answer, or failed as a whole (not an answer about one item, such as a 404 for a show
    that was removed): its other items aren't asked again in this follow-up."""
    if isinstance(e, ApiError):
        return e.status is None or e.status >= 500 or e.status in (408, 429)
    return isinstance(e, OSError)


def _other_current_file(ctx, a, down: set | None = None) -> str | None:
    """The file Sonarr/Radarr has for this item now, when it's a different one from the replacement FrameMedic is
    following (a download you picked yourself, or an upgrade) and it's really in your library; else None (also
    when they can't be asked: nothing is decided on a guess). down: connections that didn't answer earlier in this
    follow-up, which aren't asked again (so a server that's down can't hold a scan up item after item)."""
    arr = ctx.arrs.get(a["service"]) if a["service"] else None
    if not arr or not hasattr(arr, "current_file"):
        return None
    if down is not None and a["service"] in down:
        return None
    try:
        cur = arr.current_file(a["parent_id"], json.loads(a["item_ids"] or "[]"))
    except Exception as e:            # noqa: BLE001 - can't ask: nothing changes
        if down is not None and _unreachable(e):
            down.add(a["service"])
        return None
    if not cur or not isinstance(cur, str):
        return None
    cur = os.path.normpath(cur)
    # (a difference only in letter case isn't taken for another file here; deleting still needs the exact path)
    if a["new_path"] and os.path.normcase(cur) == os.path.normcase(os.path.normpath(a["new_path"])):
        return None
    if not _in_library(ctx, cur) or _shares_key(cur) or _in_quarantine(ctx, a, cur):
        return None
    return cur


def _arrive(con, a, p: str, note: str = "") -> None:
    """The item's file is now `p`: it's the replacement being followed. It must pass a check of its own made after
    now, and any earlier verification (of another file) no longer counts, so the quarantine period starts again
    once it passes."""
    con.execute("UPDATE actions SET status='replaced', new_path=?, arrived_at=?, arrival_seq=?, verified_at=NULL, "
                "verified_size=NULL, verified_mtime=NULL, verified_qid=NULL, verified_seq=NULL, verified_proof=NULL, "
                "wait_kind=NULL, wait_reason=NULL, wait_since=NULL, note=CASE WHEN instr(COALESCE(note,''), ?) > 0 "
                "THEN note ELSE COALESCE(note,'')||? END, updated=? WHERE id=?",
                (p, now(), store.next_seq(con), note, note, now(), a["id"]))
    # a check made before it was noticed doesn't count: queue one of its own; and a checksum taken of
    # whatever was at this path before belongs to that file, not this one: a new baseline is taken
    con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL", (now(), key_of(p)))
    con.execute("UPDATE files SET hash=NULL, hash_at=NULL, hash_status=NULL, hash_detail=NULL, "
                "hash_error=NULL, hash_error_at=NULL, hash_again=NULL WHERE pkey=?",
                (key_of(p),))


SWAPPED_NOTE = ("; Sonarr/Radarr now has a different file for it (one you picked, or an upgrade): that file is "
                "checked instead, and the quarantine period starts again once it passes")


def _several_items(a) -> bool:
    try:
        return len(json.loads(a["item_ids"] or "[]")) > 1
    except (TypeError, ValueError):
        return False


UNCHECKABLE = "The new copy couldn't be checked"


def _new_copy_trouble(con, a, checked_after: bool) -> tuple[str | None, str, bool]:
    """What keeps a downloaded new copy (which hasn't failed) from passing its check: (why, what you can do, True
    when another scan won't change it). None: nothing is wrong, its check just hasn't run yet."""
    again = "Search for it again in Sonarr/Radarr: a new download is followed"
    later = con.execute(                  # (one whose download is really being followed)
        "SELECT id FROM actions WHERE pkey=? AND id>? AND imported IS NULL AND quarantine_path IS NOT NULL AND ("
        "status IN ('pending','in_progress','replaced') OR (status='needs_attention' AND stage IN "
        "('searched','deleting','deleted'))) ORDER BY id DESC", (key_of(a["new_path"]), a["id"])).fetchone()
    if later:
        return f"The new copy was replaced again (#{later[0]}): that download is followed", "", False
    if not os.path.exists(a["new_path"]):
        return "The new copy can't be found (it was removed, or its drive is offline)", again, False
    f = con.execute("SELECT * FROM files WHERE pkey=?", (key_of(a["new_path"]),)).fetchone()
    if not f:
        return ("The new copy isn't in FrameMedic's list of your library yet (if it stays that way, its type or name "
                "is one that's skipped)"), "Check it yourself, then restore the original or use Ready to delete", False
    yours = "If it plays fine, use Ready to delete to remove the original; if not, ask for another replacement " \
            "(Files > Replace on next run)"
    if f["user_override"] == "replace":
        return "You asked for another replacement: a full Auto-replace scan starts it", "", False
    if f["verdict"] == "ignored":
        return "You set the new copy to Ignore, so its check doesn't count", yours, True
    if f["verdict"] == "corrupt" and f["imported"] != 1 and (
            max(f["probe_at"] or 0, f["deep_at"] or 0, f["hash_at"] or 0) >= (a["arrived_at"] or a["updated"] or 0)):
        return "The new copy failed its check too", ("Restore the original, or ask for another replacement (Files > "
                                                     "Replace on next run)"), True
    failed = next((f[c + "_detail"] or "no details" for c in ("probe", "deep") if f[c + "_status"] == "error"), None)
    if failed is None and f["deep_status"] and not f["local_deep_qid"] and not f["imported"] \
            and (f["deep_at"] or 0) >= (a["arrived_at"] or a["updated"] or 0):
        failed = "it changed or was in use meanwhile"
    if failed is None and store.read_error(f):
        return (f"{UNCHECKABLE} to its end: {_shorter(store.read_error(f))}",
                "Don't delete the original yet: this copy may not be readable", False)
    if failed is not None:
        return f"{UNCHECKABLE}: {_shorter(failed)}", yours, False
    if checked_after and f["verdict"] == "suspect":
        said = [f[c + "_detail"] or "no details" for c in ("deep", "probe", "hash", "meta")
                if f[c + "_status"] in ("suspect", "corrupt")]
        if not said:                     # (often just not analysed yet)
            return "The new copy passed its check, but your media server says it can't read it", yours, False
        return f"The new copy's check wasn't clean: {_shorter(said[0])}", yours, True
    return None, "", False


def _shorter(text: str, limit: int = 200) -> str:
    """A check's reason without its general advice, cut where a part of it ends."""
    text = text.split(". This isn't damage")[0]
    if len(text) <= limit:
        return text
    parts = text[:limit + 2].rpartition("; ")
    return parts[0] or text[:limit].rpartition(" ")[0] + " ..."


def _say_what_to_do(con, a, why: str, todo: str) -> None:
    """For a new copy that needs your attention (cleared by itself once its status changes)."""
    _set_wait(con, a, "check", f"{why}. The original is kept. {todo}".rstrip(" .") + ".")


def _follow_unproven_copy(con, a, checked_after: bool, rc: dict) -> None:
    """A downloaded new copy that hasn't passed or failed: say what's in the way, and once that's final, or has
    lasted as long as a download may take, ask for your attention. It's still followed after that."""
    why, todo, final = _new_copy_trouble(con, a, checked_after)
    if not why:
        # (a copy that couldn't be checked is being checked again: its reason and time stay until there's a result)
        if not ((a["wait_reason"] or "").startswith(UNCHECKABLE) and con.execute(
                "SELECT 1 FROM files WHERE pkey=? AND deep_status IS NULL", (key_of(a["new_path"]),)).fetchone()):
            _set_wait(con, a, None)
        return
    since = a["wait_since"] if a["wait_kind"] == "check" and a["wait_since"] else now()
    if final or now() - since > 3600 * rc["replacement_timeout_hours"]:
        con.execute("UPDATE actions SET status='needs_attention', note=COALESCE(note,'')||?, updated=? WHERE id=?",
                    (f"; {why[0].lower() + why[1:]}", now(), a["id"]))
        log.warning("action %d: the new copy hasn't passed its check - paused for review", a["id"])
        _say_what_to_do(con, {**dict(a), "status": "needs_attention"}, why, todo)
    else:
        _set_wait(con, a, "check", f"{why}. It's tried again at the next scan.")


def followed_copies(con) -> list[str]:
    """The files that replacements are waiting on: downloaded, and not yet passed a check of their own."""
    return sorted({key_of(r[0]) for r in con.execute(
        "SELECT new_path FROM actions WHERE status='replaced' AND new_path IS NOT NULL AND imported IS NULL")})


def start_followed_rechecks(con, ctx: Context) -> int:
    """A new copy the follow-up just queued for its own check gets it in this scan, once it's settled (a copy
    still being written waits for the next one)."""
    keys = followed_copies(con)
    if not keys:
        return 0
    cut = now() - 60 * ctx.cfg["checks"]["min_file_age_minutes"]
    return store.start_queued_rechecks(con, f"pkey IN ({','.join('?' * len(keys))}) AND {SETTLED_SQL}",
                                       (*keys, cut))


def follow_up_actions(con, ctx: Context, purge: bool = True, deletions_considered: bool = True,
                      should_stop=None) -> dict:
    """Earlier replacements: arrived? timed out? verified? Then, and only then, delete old originals.

    A quarantined original is deleted only when (1) its replacement arrived, (2) that new file passed a
    deep check made after it arrived, and (3) the retention period has passed since that check. Never while
    the safety brake is on, and never for files held in quarantine without a replacement."""
    rc = ctx.cfg["replace"]
    out = {"replaced": 0, "timed_out": 0, "purged": 0}
    down: set = set()                # connections that didn't answer in this follow-up: not asked again
    # waiting for a download; and ones that timed out, in case one arrives later (picked by you, or found late)
    # (also ones interrupted before their search was sent: you may have searched for it yourself)
    for a in con.execute("SELECT * FROM actions WHERE status='pending' OR (status='needs_attention' AND "
                         "stage IN ('searched','deleting','deleted') AND new_path IS NULL AND "
                         "quarantine_path IS NOT NULL AND imported IS NULL)").fetchall():
        con.commit()                 # never hold the database while asking Sonarr/Radarr
        if should_stop and should_stop():
            return out               # (a short run asked to stop: each item is finished or untouched)
        late = a["status"] == "needs_attention"
        arr = ctx.arrs.get(a["service"])
        p, why = None, None                   # why: what's in the way of noticing its download, if anything is
        if not arr:
            why = "Its Sonarr/Radarr connection is gone or can't be used (see Connections)"
        elif a["service"] in down:
            why = f"{arr.name} couldn't be asked about it"
        else:
            try:
                p = arr.current_file(a["parent_id"], json.loads(a["item_ids"]))
            except Exception as e:            # noqa: BLE001 - (one item's odd answer never stops the others)
                log.warning("action %d: cannot ask %s: %s", a["id"], arr.name,
                            e if isinstance(e, ApiError) else type(e).__name__)
                if _unreachable(e):
                    down.add(a["service"])
                why = (f"{arr.name} doesn't have this item any more"
                       if isinstance(e, ApiError) and e.status == 404 else f"{arr.name} couldn't be asked about it")
        if p and _in_quarantine(ctx, a, p):
            p = None                          # (never the quarantined original itself)
        if p and (not _in_library(ctx, p) or _shares_key(p)):   # a file that's really there, in your library
            log.info("action %d: %s names a new file that isn't in your library folders yet; waiting", a["id"],
                     arr.name)
            p, why = None, (f"{arr.name} has a new file for it that FrameMedic can't find in your library folders "
                            "(check the folders on Connections)")
        if p and a["stage"] != "searched" and late and (
                not a["quarantine_qid"] or quick_id(p) in (None, a["quarantine_qid"])):
            p = None                          # (interrupted: only a file that surely isn't the original again)
        if p:                                 # the path as named (never swapped for an inventory spelling)
            p = os.path.normpath(p)
        if p:
            _arrive(con, a, p, ("; a replacement arrived after the timeout" if a["stage"] == "searched" else
                                "; a replacement arrived") if late else "")
            out["replaced"] += 1
            log.info("action %d: replacement arrived%s", a["id"], " (after the timeout)" if late else "")
        elif not late and why and now() - (a["wait_since"] if a["wait_kind"] == "download" and a["wait_since"]
                                           else now()) > 3600 * rc["replacement_timeout_hours"]:
            con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                        (f"no replacement noticed for {rc['replacement_timeout_hours']}h: {why}", now(), a["id"]))
            out["timed_out"] += 1
        elif not late and not why and now() - a["created"] > 3600 * rc["replacement_timeout_hours"]:
            several = (". It held several episodes: if they came as separate files, check those, then use Ready to "
                       "delete" if _several_items(a) else "")
            con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                        (f"no replacement downloaded within {rc['replacement_timeout_hours']}h{several}", now(), a["id"]))
            out["timed_out"] += 1
        elif not late:
            _set_wait(con, a, "download" if why else None, f"{why}. It's tried again at the next scan." if why else None)
    for a in con.execute("SELECT * FROM actions WHERE (status IN ('replaced','superseded') OR "
                         "(status='needs_attention' AND stage IN ('searched','deleting','deleted'))) AND new_path IS NOT NULL "
                         "AND imported IS NULL").fetchall():
        con.commit()             # never hold the database while asking Sonarr/Radarr
        if should_stop and should_stop():
            return out
        if a["status"] != "superseded":
            other = _other_current_file(ctx, a, down)
            if other:                            # the file being followed isn't the item's file any more
                _arrive(con, a, other, SWAPPED_NOTE)
                log.info("action %d: Sonarr/Radarr has a different file for it now; checking that one", a["id"])
                continue
        if a["arrival_seq"] is None and a["new_path"]:
            # an arrival recorded by an earlier version (after a downgrade): it gets one now, and a check after it
            con.execute("UPDATE actions SET arrival_seq=? WHERE id=?", (store.next_seq(con), a["id"]))
            con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL",
                        (now(), key_of(a["new_path"])))
            continue
        f = con.execute("SELECT verdict, deep_at, probe_at, hash_at, size, mtime, deep_detail, probe_detail, imported, "
                        "local_deep_at, local_deep_qid, local_deep_seq, local_deep_status, local_deep_proof FROM "
                        "(SELECT *, deep_status AS local_deep_status FROM files) WHERE pkey=?",
                        (key_of(a["new_path"] or ""),)).fetchone()
        arrived = a["arrived_at"] or a["updated"] or 0
        # the verdict is about the new file, from a check made here (never one from an imported database)
        # only a deep check this PC made of this exact file counts (never an imported one, never one of another
        # file that was at this path): the check's fingerprint must be the file's fingerprint now
        # and only one made after its arrival, in this database's own order of events (never a clock)
        checked_after = bool(f and not f["imported"] and f["local_deep_qid"]
                             and f["local_deep_qid"] == quick_id(a["new_path"])
                             and a["arrival_seq"] and (f["local_deep_seq"] or 0) > a["arrival_seq"]
                             and f["local_deep_proof"] == store.check_proof(f["local_deep_seq"], f["local_deep_qid"],
                                                                            f["local_deep_status"]))
        failed_here = f and f["imported"] == 2               # failed a quick check made here
        if f and not checked_after and not failed_here:          # (one you marked Replace goes ahead instead)
            con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL "
                        "AND COALESCE(user_override, '') <> 'replace'",
                        (now(), key_of(a["new_path"])))
        why: list = []
        if f and checked_after and f["verdict"] == "ok" and not _still_its_file(ctx, a, a["new_path"], why):
            log.info("action %d: can't confirm with Sonarr/Radarr that %s is still its file; waiting", a["id"],
                     a["new_path"])
            if a["status"] != "superseded":           # (a superseded one's reason is about its original, below)
                _set_wait(con, a, "confirm", f"Passed its check, but {_why_not(why)}.")
        elif f and checked_after and f["verdict"] == "ok":
            con.execute("UPDATE actions SET status='verified', verified_at=?, verified_size=?, verified_mtime=?, "
                        "verified_qid=?, verified_seq=?, verified_proof=?, updated=? WHERE id=?",
                        (now(), f["size"], f["mtime"], f["local_deep_qid"], f["local_deep_seq"],
                         store.verification_proof(a["id"], a["arrival_seq"], f["local_deep_seq"], f["local_deep_qid"]),
                         now(), a["id"]))
            # the re-check queued when it arrived is used up by this check (one you asked for later is kept)
            con.execute("UPDATE files SET queued=NULL, queued_at=NULL WHERE pkey=? AND queued='recheck' AND "
                        "queued_at <= ?", (key_of(a["new_path"]), (a["arrived_at"] or 0) + 5))
            log.info("action %d: the new copy passed its check", a["id"])
            after_verified(con, ctx, a)
        elif a["status"] == "replaced" and f and \
                max(f["probe_at"] or 0, f["deep_at"] or 0, f["hash_at"] or 0) >= arrived and f["verdict"] == "corrupt":
            # never replace again automatically: both copies failing (often the same way) usually means the
            # check is wrong, not the files. Both copies are kept until you decide.
            same = signature(f["deep_detail"] or f["probe_detail"]) == signature(a["reason"])
            con.execute("UPDATE actions SET status='needs_attention', note=COALESCE(note,'')||?, updated=? "
                        "WHERE id=?", ("; the new copy failed its check too" + (" in the same way, which usually "
                                       "means the check is wrong rather than both files" if same else "") +
                                       ". Paused: both copies are kept; restore the original or ask for another "
                                       "replacement (Files > Replace on next run)", now(), a["id"]))
            log.warning("action %d: the new copy failed its check too%s - paused for review", a["id"],
                        " (same failure)" if same else "")
        elif a["status"] == "replaced":
            _follow_unproven_copy(con, a, checked_after, rc)
        elif a["status"] == "needs_attention" and a["wait_kind"] == "check":
            why, todo, _final = _new_copy_trouble(con, a, checked_after)
            if why:
                _say_what_to_do(con, a, why, todo)    # (as it is now)
            elif not a["wait_reason"].startswith(UNCHECKABLE):          # (e.g. its drive is back)
                _say_what_to_do(con, a, "The new copy is waiting for its check", "")
        elif a["status"] != "superseded":
            _set_wait(con, a, None)                   # (no longer waiting on Sonarr/Radarr)
    for a in con.execute("SELECT * FROM actions WHERE status='verified' AND quarantine_path IS NOT NULL "
                         "AND imported IS NULL AND delete_requested IS NULL").fetchall():
        con.commit()             # never hold the database while asking Sonarr/Radarr
        if should_stop and should_stop():
            return out
        other = _other_current_file(ctx, a, down)
        if other:                # its checked replacement was swapped for another file: that one is checked too
            _arrive(con, a, other, SWAPPED_NOTE)
            log.info("action %d: Sonarr/Radarr has a different file for it now; checking that one before the "
                     "original is deleted", a["id"])
    for a in con.execute("SELECT * FROM actions WHERE status='needs_attention' AND quarantine_path IS NULL").fetchall():
        f = con.execute("SELECT verdict FROM files WHERE pkey=?", (a["pkey"],)).fetchone()
        if not f or f["verdict"] in ("ok", "ignored"):
            con.execute("UPDATE actions SET status='resolved', updated=? WHERE id=?", (now(), a["id"]))
    con.commit()
    restore_monitoring(con, ctx)               # (FrameMedic's own change, put back in any mode)
    if not purge:
        if not deletions_considered:          # (Report only; an Auto-replace scan's second pass keeps them)
            _drop_unasked(con)
        con.commit()
        return out
    if brake_message() or signature_brake(con, ctx):
        log.info("safety brake is on: no quarantined files are deleted until it's released")
        _drop_unasked(con)
        con.commit()
        return out
    bad = _failing_drive(con, ctx)
    if bad:
        log.info("no quarantined files are deleted for now: %s", drives.why_paused(bad))
        _drop_unasked(con)
        con.commit()
        return out
    cutoff = now() - 86400 * rc["quarantine_days"]
    legacy = 0
    for a in con.execute("SELECT * FROM actions WHERE status IN ('verified','superseded') "
                         "AND quarantine_path IS NOT NULL AND imported IS NULL").fetchall():
        con.commit()             # never hold the database while asking Sonarr/Radarr
        if a["restore_asked"]:   # kept until you restore it, or use Ready to delete (deletion_outlook says so)
            _set_wait(con, a, None)
            continue
        try:
            multi = len(json.loads(a["item_ids"] or "[]")) > 1
        except ValueError:
            multi = False
        if a["status"] == "verified":
            ok = a["verified_at"] is not None and a["verified_at"] < cutoff
            good = a
        else:   # a bad replacement: delete the old original only once a LATER replacement was verified
            good = next((g for g in con.execute(
                "SELECT * FROM actions WHERE item_key=? AND id>? AND status='verified' "
                "AND verified_at IS NOT NULL AND verified_at<? AND imported IS NULL ORDER BY verified_at DESC",
                (a["item_key"], a["id"], cutoff)).fetchall() if _fine_or_rebound(con, g)[0]), None)
            ok = good is not None
            if not ok and not multi:
                _set_wait(con, a, "kept", _superseded_kept_why(con, a, cutoff))
        if multi and (ok or a["status"] == "superseded"):   # several episodes in one file: deleting it is your call
            _set_wait(con, a, "kept", "Kept: it holds several episodes, so deleting it is your call (Ready to "
                                      "delete).")
            continue
        if not ok:
            if a["status"] == "verified":
                _set_wait(con, a, None)               # (in its quarantine period: nothing to explain)
            continue
        if not a["quarantine_qid"]:
            # moved by a version that didn't record which file it put there: never deleted automatically (its
            # replacement is still followed, from the database alone: gone, or another file in its place)
            fine, why, good = _fine_or_rebound(con, good)
            if not fine and why == "gone" and _not_fine_any_more(con, a, good, fine, why):
                continue            # (a check from before 0.2.0 isn't "changed": it stays kept, never deleted)
            _set_wait(con, a, "kept", LEGACY_KEPT)
            legacy += 1
            continue
        why = []
        if not _still_its_file(ctx, good, good["new_path"], why):          # asked first: it can take a moment
            log.info("action %d: not deleting the original: Sonarr/Radarr can't confirm its replacement", a["id"])
            _set_wait(con, a, "confirm", f"Kept: {_why_not(why)}.")
            continue
        # (no reason cleared here: _purge_one deletes it, says why it's kept, or moves it on; so a reason that
        # still holds keeps its time)
        # from here to the deletion the replacement is held: nothing can change, move or replace it meanwhile
        held = _hold_unchanged(good["new_path"]) if good["new_path"] else None
        try:
            # without a hold nothing is deleted (the checks still run, so a replacement that's gone is noted)
            _purge_one(con, ctx, a, good, rc, out, held=held)
        finally:
            _release(held)
    if legacy:
        log.info("%d quarantined original(s) are past their quarantine period but were moved there by an earlier "
                 "version, so they aren't deleted automatically: use Ready to delete on Replacements", legacy)
    prune_quarantine_dirs(ctx.cfg)
    con.commit()
    return out


LEGACY_KEPT = ("Kept: an earlier version moved it into quarantine without recording which file it was, so it isn't "
               "deleted automatically. Tick it and use Ready to delete.")


def deletion_outlook(a, cfg: dict, at: float | None = None, brake: bool = False, failing: bool = False) -> str:
    """When the quarantined original of action `a` (a quarantine_list row) will be deleted, or why it won't be, in
    a few words for the Replacements page. Display only: follow_up_actions decides."""
    at = now() if at is None else at
    rc = cfg.get("replace") or {}
    days = float(rc.get("quarantine_days") or 0)
    st = a["status"]
    keys = a.keys() if hasattr(a, "keys") else a
    if a["delete_requested"]:
        return "Soon: you marked it Ready to delete (now, or once the scan that's going finishes)"
    if st == "held":
        return "Not automatically: there's no Sonarr/Radarr to replace it. Restore it or use Ready to delete"
    if a["imported"]:
        return "Not automatically: it came from an imported database. Use Ready to delete"
    try:
        multi = len(json.loads(a["item_ids"] or "[]")) > 1
    except ValueError:
        multi = False
    if multi:
        return "Not automatically: it holds several episodes. Use Ready to delete"
    if "restore_asked" in keys and a["restore_asked"]:
        return "Not automatically: you asked to restore it. Use Restore again, or Ready to delete"
    if not a["quarantine_qid"] and st in ("pending", "replaced", "verified", "needs_attention", "superseded"):
        return "Not automatically: quarantined by a version before 0.2.0. Use Ready to delete"
    period = f"{days:g} day{'s' if days != 1 else ''}"
    if st == "pending":
        return f"Not yet: {period} after its replacement downloads and passes its check"
    if st == "replaced":
        return f"Not yet: {period} after the new copy passes its check"
    if st == "needs_attention":
        if "stage" in keys and a["stage"] == "searched" and not a["new_path"]:
            return f"Not yet: the download timed out. {period} after a replacement arrives and passes its check"
        return "Not while it needs your attention"
    if st == "superseded":
        reason = a["wait_reason"] if "wait_reason" in keys and a["wait_reason"] else ""
        return reason or f"Once a later replacement passes its check and {period} have passed"
    if st != "verified":
        return ""
    if "wait_kind" in keys and a["wait_kind"] in ("kept", "confirm") and a["wait_reason"]:
        return a["wait_reason"].rstrip(".")
    due = (a["verified_at"] or at) + days * DAY
    if cfg.get("mode") != "replace":
        when = "Not while FrameMedic is set to Report only (Settings > Replacement)"
    elif brake:
        when = "Not while the safety brake is on"
    elif failing:
        when = "Not while a drive reports failing (Drives)"
    else:
        when = ""
    if due > at:
        left = due - at
        n = f"{left / DAY:.0f} days" if left >= 1.5 * DAY else (f"{left / 3600:.0f} hours" if left >= 5400 else
                                                                  f"{max(1, round(left / 60))} minutes")
        text = f"In {n} ({fmt_ts(due)})"
        return f"{text}. {when}" if when else text
    return when or "Now: at the next Auto-replace scan, after a last check of its replacement"


OUTLOOK_TIP = ("A quarantined original is deleted by the first Auto-replace scan after its quarantine period "
               "(Settings > Replacement), which starts when its new copy passes its check. Right before deleting, "
               "FrameMedic makes sure the new copy is still there, unchanged and Sonarr/Radarr's file; if not, it's "
               "kept and this column says why. If Sonarr/Radarr has a different file for it, that file is checked "
               "and the period starts again.")


def _drop_unasked(con) -> None:
    """Deletions aren't being considered this time (Report only, the brake, a failing drive): an earlier
    reason why an original is kept is no longer current."""
    con.execute("UPDATE actions SET wait_kind=NULL, wait_reason=NULL, wait_since=NULL WHERE wait_kind IS NOT NULL "
                "AND status IN ('verified','superseded')")


def _superseded_kept_why(con, a, cutoff: float) -> str:
    """Why the original of a replacement that was bad too is still in quarantine (display only; the decision
    is follow_up_actions')."""
    later = con.execute("SELECT status, verified_at FROM actions WHERE item_key=? AND id>? AND imported IS NULL",
                        (a["item_key"], a["id"])).fetchall()
    if any(r["status"] in ("pending", "in_progress", "replaced") for r in later):
        return "Kept until a later replacement passes its check and its quarantine period ends."
    ver = [r for r in later if r["status"] == "verified" and r["verified_at"] is not None]
    if any(r["verified_at"] >= cutoff for r in ver):
        return "Kept until the later replacement's quarantine period ends."
    if any(r["status"] == "purged" for r in later) and not ver:
        return "Kept: deleting it is your call (Ready to delete)."
    return "Kept: no later replacement is confirmed good right now."


def _rebind_later_check(con, a) -> bool:
    """A verified replacement checked again later (the same, unchanged file, still good): the verification is
    tied to that later check, made by this version on this PC after the arrival, instead of starting the
    quarantine period again. Only for a verification this version recorded itself."""
    keys = a.keys() if hasattr(a, "keys") else a
    if "verified_seq" not in keys or not a["verified_proof"] or not a["verified_qid"] or not a["arrival_seq"] \
            or not a["verified_seq"] or a["verified_proof"] != store.verification_proof(
                a["id"], a["arrival_seq"], a["verified_seq"], a["verified_qid"]):
        return False                     # only a verification this version recorded, bound to its own check
    f = con.execute("SELECT verdict, deep_status, local_deep_qid, local_deep_seq, local_deep_proof FROM files "
                    "WHERE pkey=?", (key_of(a["new_path"] or ""),)).fetchone()
    if not f or f["verdict"] != "ok" or f["local_deep_qid"] != a["verified_qid"] or not f["local_deep_seq"] \
            or f["local_deep_seq"] <= a["arrival_seq"] \
            or f["local_deep_proof"] != store.check_proof(f["local_deep_seq"], f["local_deep_qid"], f["deep_status"]):
        return False
    con.execute("UPDATE actions SET verified_seq=?, verified_proof=?, updated=? WHERE id=?",
                (f["local_deep_seq"], store.verification_proof(a["id"], a["arrival_seq"], f["local_deep_seq"],
                                                               f["local_deep_qid"]), now(), a["id"]))
    con.commit()
    return True


def _fine_or_rebound(con, g, read: str | None = None):
    """_replacement_still_fine, after tying a verification to a later check of the same file (see
    _rebind_later_check). Returns (fine, why, the action row as it is now)."""
    fine, why = _replacement_still_fine(con, g, read=read)
    if not fine and why == NOT_CHECKED_HERE and g["status"] == "verified" and _rebind_later_check(con, g):
        g = con.execute("SELECT * FROM actions WHERE id=?", (g["id"],)).fetchone()
        fine, why = _replacement_still_fine(con, g, read=read)
    return fine, why, g


def _not_fine_any_more(con, a, good, fine: bool, why: str) -> bool:
    """After _fine_or_rebound: a replacement that isn't there, unchanged and good any more moves the action on (a
    file that took its place is checked, and the period starts again; one that's gone needs your attention) and
    says why its original is kept. True when it isn't fine."""
    if not fine and why in ("changed since its check", NOT_CHECKED_HERE) and a["status"] == "verified":
        # another file took its place: it has to pass its own check, and the period starts again
        con.execute("UPDATE actions SET status='replaced', verified_at=NULL, verified_proof=NULL, arrived_at=?, "
                    "arrival_seq=?, updated=? WHERE id=?", (now(), store.next_seq(con), now(), a["id"]))
        con.execute("UPDATE files SET hash=NULL, hash_at=NULL, hash_status=NULL, hash_detail=NULL, "
                    "hash_error=NULL, hash_error_at=NULL, hash_again=NULL WHERE pkey=?",
                    (key_of(good["new_path"] or ""),))
        con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=? AND queued IS NULL",
                    (now(), key_of(good["new_path"] or "")))
    if fine:
        return False
    if why == "gone" and a["status"] == "verified":   # it must still be there, unchanged and good, right now
        con.execute("UPDATE actions SET status='needs_attention', note=COALESCE(note,'')||?, updated=? "
                    "WHERE id=?", ("; the replacement has gone from the library, so the original stays "
                                   "in quarantine", now(), a["id"]))
    log.info("action %d: not deleting the original yet: the replacement is %s", a["id"], why)
    _set_wait(con, a, "kept", f"Kept for now: its replacement is {why}.")
    return True


def _purge_one(con, ctx, a, good, rc, out, held=None) -> None:
    """The last checks and the deletion of one original, while its replacement is held: the checks read the held
    file itself, and the original is deleted only if the library path still leads to that file."""
    exact = _bound_path(held, good["new_path"]) if held else None
    fine, why, good = _fine_or_rebound(con, good, read=exact)        # then the files themselves, last
    if _not_fine_any_more(con, a, good, fine, why):
        return
    q = a["quarantine_path"]
    if not os.path.exists(q):
        log.info("action %d: not deleting the original: it can't be found in quarantine right now", a["id"])
        _set_wait(con, a, "kept", "Kept for now: its file can't be found in quarantine (its drive may be offline, "
                                  "or it was removed).")
        return                            # gone, or its drive is offline: nothing is decided now
    if not _quarantine_unchanged(con, a):
        if a["quarantine_qid"]:
            con.execute("UPDATE actions SET status='needs_attention', note=COALESCE(note,'')||?, updated=? "
                        "WHERE id=?", ("; the file in quarantine isn't the one FrameMedic put there, so it wasn't "
                                       "deleted", now(), a["id"]))
        return                            # older entries without a fingerprint: Ready to delete is yours
    if os.name == "nt" and not (held and exact and _same_file(held, good["new_path"])):
        log.info("action %d: not deleting the original: its replacement couldn't be held at its path", a["id"])
        _set_wait(con, a, "kept", "Kept for now: its replacement was in use, so it couldn't be checked one last "
                                  "time. It's tried again next scan.")
        return
    con.commit()
    # Restore can have been pressed since. From here to the next commit it can't
    if not con.execute("UPDATE actions SET restore_asked=NULL WHERE id=? AND restore_asked IS NULL", (a["id"],)).rowcount:
        log.info("action %d: not deleting the original: you asked to restore it", a["id"])
        return
    try:
        log.info("deleting %s (quarantine period over)", q)
        os.remove(q)                      # the same check just proved this is FrameMedic's file
        log_deletion(q, f"original of {a['path']}; replaced by {good['new_path']}, which passed its check "
                        f"on {fmt_ts(good['verified_at'])}; kept {rc['quarantine_days']} days after that")
        _remove_sidecar(q, a)
        con.execute("UPDATE actions SET status='purged', updated=? WHERE id=?", (now(), a["id"]))
        out["purged"] += 1
    except OSError as e:
        log.warning("action %d: cannot delete %s: %s", a["id"], q, e)
        _set_wait(con, a, "kept", "Kept for now: Windows wouldn't let it be deleted (it may be in use). It's "
                                  "tried again next scan.")


def _confirm_its_file(ctx, a, path: str) -> str | None:
    """None when Sonarr/Radarr confirm, right now, that `path` is the file of this item (so a check of that path
    is a check of the replacement); otherwise why not, in a few words (never a server's own text)."""
    arr = ctx.arrs.get(a["service"]) if a["service"] else None
    if not arr or not hasattr(arr, "current_file"):
        return "its Sonarr/Radarr connection can't be used (see Connections)"
    name = getattr(arr, "name", None) if isinstance(getattr(arr, "name", None), str) else "Sonarr/Radarr"
    try:
        cur = arr.current_file(a["parent_id"], json.loads(a["item_ids"] or "[]"))
    except Exception:                 # noqa: BLE001 - any doubt means "not confirmed"
        return f"{name} couldn't be asked to confirm the replacement"
    if not cur:
        return f"{name} reports no file for this item"
    # exactly the same path (not just the same letters in another case: a case-sensitive folder can hold both)
    if os.path.normpath(cur) != os.path.normpath(path):
        return f"{name} reports a different file for this item"
    return None


def _still_its_file(ctx, a, path: str, why: list | None = None) -> bool:
    """Sonarr/Radarr confirm, right now, that `path` is the file of this item. why: gets the reason when not."""
    r = _confirm_its_file(ctx, a, path)
    if r and why is not None:
        why.append(r)
    return r is None


def _why_not(why: list) -> str:
    return why[0] if why else "Sonarr/Radarr couldn't confirm the replacement"


def _set_wait(con, a, kind: str | None, reason: str | None = None) -> None:
    """Why the action `a` (its row) is waiting, or its quarantined original is kept, for the Replacements page
    (kind "confirm": Sonarr/Radarr can't confirm its replacement; "kept": why the original stays). None clears
    it. Display only: no decision reads it. Its time is kept while the kind stays the same; a change of status
    clears it (store.TRIGGERS). Writes only when it changes, and never leaves the database held."""
    row = con.execute("SELECT wait_kind, wait_reason FROM actions WHERE id=?", (a["id"],)).fetchone()
    have = (row[0], row[1]) if row else (None, None)          # (the row now: `a` can be from before a change)
    want = (kind, reason) if kind and reason else (None, None)
    if want == have:
        return
    held = con.in_transaction
    if kind and reason:
        con.execute("UPDATE actions SET wait_kind=?, wait_reason=?, wait_since=CASE WHEN wait_kind=? AND "
                    "wait_since IS NOT NULL THEN wait_since ELSE ? END WHERE id=? AND status=?",
                    (kind, reason, kind, now(), a["id"], a["status"]))
    else:
        con.execute("UPDATE actions SET wait_kind=NULL, wait_reason=NULL, wait_since=NULL WHERE id=?", (a["id"],))
    if not held:
        con.commit()


def _write_note(con, aid: int, q: str, note: dict) -> None:
    """Write FrameMedic's .json note next to a quarantined file and record its fingerprint."""
    import hashlib
    data = json.dumps(note, indent=2).encode("utf-8")
    try:
        with open(q + ".json", "xb") as fh:       # never over an existing file
            fh.write(data)
    except OSError:
        return
    con.execute("UPDATE actions SET note_hash=? WHERE id=?", (hashlib.sha256(data).hexdigest(), aid))


def _remove_sidecar(q: str, a) -> None:
    """Remove the .json note next to a quarantined file only if it's exactly the note FrameMedic wrote for
    this item (its recorded fingerprint). Notes from older versions have none and are left in place."""
    import hashlib
    keys = a.keys() if hasattr(a, "keys") else a
    want = a["note_hash"] if "note_hash" in keys else None
    if not want:
        return
    p = q + ".json"
    try:
        with open(p, "rb") as fh:
            same = hashlib.sha256(fh.read()).hexdigest() == want
    except OSError:
        return
    if same:
        try:
            os.remove(p)
        except OSError:
            pass


def _replacement_still_fine(con, a, read: str | None = None) -> tuple[bool, str]:
    """Is the replacement still in the library, unchanged since it was checked, and still good? read: where to
    read the file itself (the held file's own path), when it's held."""
    p = a["new_path"]
    if not p or not os.path.exists(read or p):
        return False, "gone"
    f = con.execute("SELECT verdict, size, mtime, local_deep_at, local_deep_qid, local_deep_seq, local_deep_proof, "
                    "deep_status FROM files WHERE pkey=?", (key_of(p),)).fetchone()
    try:
        st = os.stat(read or p)
    except OSError:
        return False, "unreadable"
    if not f:
        return False, "not confirmed good any more"
    # which file it is comes first (so a successor is noticed and checked afresh), then whether it's good
    if st.st_size != f["size"] or abs(st.st_mtime - (f["mtime"] or 0)) > 1:
        return False, "changed since its check"
    keys = a.keys() if hasattr(a, "keys") else a
    if "verified_size" in keys:
        if a["verified_size"] is None:
            return False, "changed since its check"       # checked before 0.2: it has to pass again
        if st.st_size != a["verified_size"] or abs(st.st_mtime - (a["verified_mtime"] or 0)) > 1:
            return False, "changed since its check"       # not the exact file that passed
    if "verified_qid" in keys and (not a["verified_qid"] or quick_id(read or p) != a["verified_qid"]):
        return False, "changed since its check"           # no fingerprint yet, or a different file
    if f["verdict"] != "ok":
        return False, "not confirmed good any more"
    # the deep check that passed must be one this PC made of this exact file, after it arrived, and this version
    # must have recorded that verification itself (an older version, or a later check, leaves no matching proof)
    if not f["local_deep_qid"] or ("verified_qid" in keys and f["local_deep_qid"] != a["verified_qid"]):
        return False, NOT_CHECKED_HERE
    if "verified_proof" in keys:
        arrival = a["arrival_seq"] if "arrival_seq" in keys else None
        if not arrival or not f["local_deep_seq"] or f["local_deep_seq"] <= arrival or a["verified_proof"] != \
                store.verification_proof(a["id"], arrival, f["local_deep_seq"], f["local_deep_qid"]) or \
                f["local_deep_proof"] != store.check_proof(f["local_deep_seq"], f["local_deep_qid"], f["deep_status"]):
            return False, NOT_CHECKED_HERE
    return True, ""


NOT_CHECKED_HERE = "not deep-checked on this PC as it is now"


def _hold_unchanged(path):
    """Open path so that, until closed, nothing can write to, rename, replace or delete it (others can still
    read it, as the decoder does). None if that isn't possible (for example it's being written right now)."""
    if os.name != "nt":
        return None
    import ctypes
    import ctypes.wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    k32.CreateFileW.restype = W.HANDLE
    h = k32.CreateFileW(path, 0x80000000, 0x1, None, 3, 0, None)   # GENERIC_READ, share READ only, OPEN_EXISTING
    if not h or h == W.HANDLE(-1).value:
        return None
    return h


def _bound_path(h, path: str) -> str | None:
    """Where to read the file h holds so the reader gets exactly that file: Windows' final path for the handle;
    where Windows can't give one, the path itself, but only if nothing on it is a link or junction and it leads to
    the held file right now. Otherwise None (then nothing counts as evidence)."""
    p = _held_path(h, path)
    if p is None:
        return None
    # whichever way the path was found, it must open the held file itself: Windows can read a path differently
    # once its \\?\ prefix is gone (a folder named "Cut." is read as "Cut"), and then it's another file
    return p if _same_file(h, p) else None


def _final_path_known(h) -> bool:
    import ctypes
    import ctypes.wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetFinalPathNameByHandleW.argtypes = [W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD]
    k32.GetFinalPathNameByHandleW.restype = W.DWORD
    buf = ctypes.create_unicode_buffer(32768)
    n = k32.GetFinalPathNameByHandleW(h, buf, 32768, 0)
    return 0 < n < 32768


def _held_path(h, path: str) -> str | None:
    """The path to open while h is held so that the opener gets exactly the held file: Windows' final path for
    the handle (every link and junction resolved; a folder holding an open file can't be renamed). Where Windows
    can't give it, the path itself if nothing on it is a link or junction; otherwise None."""
    import ctypes
    import ctypes.wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetFinalPathNameByHandleW.argtypes = [W.HANDLE, W.LPWSTR, W.DWORD, W.DWORD]
    k32.GetFinalPathNameByHandleW.restype = W.DWORD
    buf = ctypes.create_unicode_buffer(32768)
    n = k32.GetFinalPathNameByHandleW(h, buf, 32768, 0)        # FILE_NAME_NORMALIZED | VOLUME_NAME_DOS
    if 0 < n < 32768:
        p = buf.value
        if p.startswith("\\\\?\\UNC\\"):
            return "\\\\" + p[8:]
        if p.startswith("\\\\?\\") and len(p) > 6 and p[5] == ":":
            return p[4:]
        return p
    try:
        d = os.path.abspath(path)
        while True:
            if os.path.lexists(d) and getattr(os.lstat(d), "st_file_attributes", 0) & 0x400:   # a link or junction
                return None
            parent = os.path.dirname(d)
            if parent == d:
                return path
            d = parent
    except OSError:
        return None


def _same_file(h, path: str) -> bool:
    """Does path lead, right now, to the file h holds (same volume and file ID)?"""
    import ctypes
    import ctypes.wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    k32.CreateFileW.restype = W.HANDLE
    k32.GetFileInformationByHandle.argtypes = [W.HANDLE, ctypes.c_void_p]
    k32.GetFileInformationByHandle.restype = W.BOOL
    k32.CloseHandle.argtypes = [W.HANDLE]

    class _Info(ctypes.Structure):
        _fields_ = [("attr", W.DWORD), ("c", W.FILETIME), ("a", W.FILETIME), ("w", W.FILETIME), ("vol", W.DWORD),
                    ("sizeh", W.DWORD), ("sizel", W.DWORD), ("links", W.DWORD), ("idh", W.DWORD), ("idl", W.DWORD)]

    def ident(handle):
        i = _Info()
        return (i.vol, i.idh, i.idl) if k32.GetFileInformationByHandle(handle, ctypes.byref(i)) else None
    other = k32.CreateFileW(path, 0x80, 0x7, None, 3, 0, None)    # FILE_READ_ATTRIBUTES, share all, OPEN_EXISTING
    if not other or other == W.HANDLE(-1).value:
        return False
    try:
        a, b = ident(h), ident(other)
        return a is not None and a == b
    finally:
        k32.CloseHandle(other)


def _release(h) -> None:
    if h:
        import ctypes
        import ctypes.wintypes as W
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CloseHandle.argtypes = [W.HANDLE]
        k32.CloseHandle(h)


def _deep_check_of_this_file(cfg, path, duration, info, is_new, *found_at):
    """The deep check, with the fingerprint of the file it read. The file is held open the whole time so nothing
    can change, rename or replace it (the decoder only reads); the fingerprint is taken before and after and kept
    only if the file was held and both match."""
    held = _hold_unchanged(path)
    exact = _bound_path(held, path) if held else None
    read = exact or path
    try:
        before = quick_id(read)
        res = checks.deep_check(cfg, read, duration, info, is_new, *found_at)
        after = quick_id(read)
        # where the read path is the path itself (no final path from Windows), it must still lead to the held file
        still = bool(exact) and (_final_path_known(held) or _same_file(held, path))
    finally:
        _release(held)
    res = dict(res)
    res["qid"] = before if held and exact and still and before and before == after else None
    return res


def _quarantine_unchanged(con, a, clicked: bool = False) -> bool:
    """Is the file in quarantine still the one FrameMedic put there? Automatic deletion needs the
    fingerprint recorded when it was moved (older entries have none: they're left for you). For Ready to
    delete, it must also be the file you clicked on."""
    q = a["quarantine_path"]
    qid = quick_id(q)
    if qid is None:
        return False
    keys = a.keys() if hasattr(a, "keys") else a
    recorded = a["quarantine_qid"] if "quarantine_qid" in keys else None
    if recorded and qid != recorded:
        return False
    if clicked:
        return bool(a["delete_qid"]) and qid == a["delete_qid"]
    return bool(recorded)


def deletion_risk(con, a, ctx=None, confirmed: dict | None = None) -> str:
    """Why deleting this quarantined copy could lose the only good copy, or "" if a good replacement is in the
    library right now. With ctx (at deletion time), Sonarr/Radarr must also confirm, right now, that the
    replacement is still the item's file."""
    try:
        multi = len(json.loads(a["item_ids"] or "[]")) > 1
    except ValueError:
        multi = False
    keys = a.keys() if hasattr(a, "keys") else a
    if ("imported" in keys and a["imported"]) or (a["item_key"] or "").startswith("imported:") or \
            a["stage"] == "imported":
        return "it was imported from another database"
    if a["status"] == "held":
        return "held: there's no replacement"
    if a["status"] == "verified":
        fine, why = _fine_or_rebound(con, a)[:2] if ctx is not None else _replacement_still_fine(con, a)
        if not fine:
            return f"its replacement is {why}"
        if ctx is not None and not _still_its_file(ctx, a, a["new_path"]):
            return "Sonarr/Radarr couldn't confirm its replacement is still the item's file"
        if confirmed is not None:
            confirmed["good"] = a["id"]
        return "it held several episodes; check each has a new copy" if multi else ""
    if multi:
        return "it held several episodes; check each one has a new copy"
    if a["status"] == "superseded":
        good = next((g for g in con.execute(
            "SELECT * FROM actions WHERE item_key=? AND id>? AND status='verified' "
            "AND verified_at IS NOT NULL AND imported IS NULL", (a["item_key"], a["id"])).fetchall()
            if (_fine_or_rebound(con, g)[0] if ctx is not None else _replacement_still_fine(con, g)[0])), None)
        if good and ctx is not None and not _still_its_file(ctx, good, good["new_path"]):
            return "Sonarr/Radarr couldn't confirm its replacement is still the item's file"
        if good and confirmed is not None:
            confirmed["good"] = good["id"]
        return "" if good else "no replacement has passed its check"
    return "no replacement has passed its check yet"


def _is_link(p: str) -> bool:
    try:
        return os.path.islink(p) or (hasattr(os.path, "isjunction") and os.path.isjunction(p))
    except OSError:
        return True


def _prune_tree(top: str) -> None:
    """Remove empty folders under (and including) top, bottom-up, never following links or junctions.
    The quarantine marker doesn't count as content."""
    try:
        entries = list(os.scandir(top))
    except OSError:
        return
    for e in entries:
        if e.is_dir(follow_symlinks=False) and not _is_link(e.path):
            _prune_tree(e.path)
    try:
        left = os.listdir(top)
    except OSError:
        return
    if left == [QUARANTINE_MARK]:
        try:
            os.remove(os.path.join(top, QUARANTINE_MARK))
            left = []
        except OSError:
            pass
    if not left:
        try:
            os.rmdir(top)
        except OSError:
            pass


def prune_quarantine_dirs(cfg):
    """Remove empty folders left in quarantine (never files). Only the dated folders FrameMedic created:
    in a FrameMedic-quarantine folder, every dated folder; in a folder you chose, only marked ones."""
    import re
    rc = cfg["replace"]
    for qd in quarantine_dirs(cfg):
        if not os.path.isdir(qd) or _is_link(qd):
            continue
        ours = rc.get("quarantine_location") != "folder" and \
            os.path.basename(os.path.normpath(qd)).lower() == rc["quarantine_dirname"].lower()
        tops = []
        for name in os.listdir(qd):
            p = os.path.join(qd, name)
            if re.fullmatch(r"\d{4}-\d\d-\d\d", name):
                tops.append(p)
            elif name == "junk" and os.path.isdir(p) and not _is_link(p):
                tops += [os.path.join(p, n) for n in os.listdir(p) if re.fullmatch(r"\d{4}-\d\d-\d\d", n)]
        for top in tops:
            if not os.path.isdir(top) or _is_link(top):
                continue
            if ours or os.path.exists(os.path.join(top, QUARANTINE_MARK)):
                _prune_tree(top)


EMPTY_BRAKE = ("Safety brake (its details weren't saved). Check the Files page for recent corrupt or suspect "
               "files before releasing it.")


def brake_message() -> str:
    """The brake's text, or "" if it's off. A brake file that exists is on, even if it's empty."""
    p = paths.brake_file()
    if not os.path.exists(p):
        return ""
    with open(p, encoding="utf-8") as fh:
        return fh.read().strip() or EMPTY_BRAKE


class BrakeLock:
    """Brake writers and releasing the brake take turns, so a brake is never lost or overwritten unseen.
    The OS releases it if the process dies; the brake file itself is never renamed or hidden."""

    def __init__(self, wait: float = 15.0):
        self.wait = wait
        self.f = None

    def __enter__(self):
        if os.name != "nt":
            return self
        import msvcrt
        self.f = open(os.path.join(paths.sub("state"), "brake.lock"), "a+")
        until = time.time() + self.wait
        while True:
            try:
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                if time.time() >= until:
                    self.f.close()
                    raise SetupError("The safety brake is busy; try again in a moment.") from None
                time.sleep(0.1)

    def __exit__(self, *a):
        if self.f is None:
            return
        import msvcrt
        try:
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.f.close()


def set_brake(text: str) -> None:
    """Put on the safety brake. Taken under the brake lock when possible; if the lock can't be had, the
    brake is written anyway (a brake is never harmful, losing one is)."""
    try:
        lock = BrakeLock(wait=60)
        lock.__enter__()
    except SetupError:
        lock = None
    try:
        p = paths.brake_file()
        tmp = p + ".new"
        with open(tmp, "w", encoding="utf-8") as fh:  # a brake that's already on is never truncated
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())          # on disk before anything that counts on it being there
        os.replace(tmp, p)
    finally:
        if lock:
            lock.__exit__(None, None, None)


def release_brake(reviewed: str | None = None) -> bool:
    """Release the safety brake. A brake set for one kind of error message won't come back for that kind.
    reviewed: the brake text you looked at; if it changed (a newer brake), it stays on. If your acceptance
    can't be saved, it stays on too. Nothing can set or clear the brake while this runs."""
    p = paths.brake_file()
    try:
        lock = BrakeLock()
        lock.__enter__()
    except SetupError:
        return False
    try:
        try:
            with open(p, encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            return False
        if reviewed is not None and (text.strip() or EMPTY_BRAKE) != reviewed.strip():
            return False
        sigs = [ln[len("signature: "):].strip() for ln in text.splitlines() if ln.startswith("signature: ")]
        if sigs:
            try:
                brake_acknowledged()              # converts an old list once
                try:
                    with open(os.path.join(paths.sub("state"), "brake-accepted.json"), encoding="utf-8") as fh:
                        acc = dict(json.load(fh))
                except (OSError, ValueError, TypeError):
                    acc = {}
                acc.update({sig: now() for sig in sigs})      # this brake's kinds are renewed; others keep their time
                _write_accepted(acc)
            except OSError:
                return False                      # couldn't save your acceptance: the brake stays on
        try:
            with open(p, encoding="utf-8") as fh:
                if fh.read() != text:             # changed after all: a newer brake stays on
                    return False
        except OSError:
            return False
        os.remove(p)
        return True
    finally:
        lock.__exit__(None, None, None)


def brake_view(text: str) -> dict:
    """The brake's text taken apart for showing: when it was set ("YYYY-MM-DD HH:MM" or ""), why (one short
    sentence), what to do next, and the kind of error message it's about (or ""). Brakes written by earlier
    versions (longer wording) read the same way; text that isn't recognised is shown as it is. The text itself
    (BRAKE.txt) keeps its format: earlier versions read it, and releasing compares it as it is."""
    import re
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    error = next((ln[len("signature: "):].strip() for ln in lines if ln.startswith("signature: ")), "")
    body = " ".join(ln for ln in lines if not ln.startswith("signature: "))
    m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s+(.*)$", body)
    when, body = (m.group(1), m.group(2)) if m else ("", body)
    body = re.sub(r"^Safety brake:\s*", "", body)
    m = re.match(r"(\d+) new corrupt files in one run \((?:limit|more than) (\d+)\)", body)
    if m:
        return {"when": when, "kind": "count", "error": error,
                "why": f"a run found {m.group(1)} new corrupt files (the limit is {m.group(2)})",
                "todo": "Check your drives, then release the brake."}
    m = re.match(r"(\d+) files (?:are )?flagged only for the same (?:kind of )?error message", body)
    if m:
        return {"when": when, "kind": "same", "error": error,
                "why": f"{m.group(1)} files are flagged only for the same kind of error (a damaged batch, or a "
                       "checking problem)",
                "todo": "Look at a few of them, then release the brake."}
    if not body or body == EMPTY_BRAKE or body.startswith("Safety brake (its details weren't saved)"):
        body = "Its details weren't saved: check the Files page for recent corrupt or suspect files, then release it."
    return {"when": when, "kind": "other", "why": body, "todo": "", "error": error}


def brake_summary(text: str | None = None) -> str:
    """The reason and what to do, as plain sentences (the command line's status)."""
    v = brake_view(brake_message() if text is None else text)
    if v["kind"] == "other":
        return v["why"]
    return f"{v['why'][0].upper()}{v['why'][1:]}. {v['todo']}"


def brake_text() -> str:
    """The brake's text as shown and as reviewed: an empty brake file reads as EMPTY_BRAKE."""
    try:
        with open(paths.brake_file(), encoding="utf-8") as fh:
            return fh.read() or EMPTY_BRAKE
    except OSError:
        return ""


def brake_on(ctx: Context) -> bool:
    """The safety brake is in use (Settings > Replacement). Switched off, no new brake is set; a brake that's
    already on stays on until you release it, and every other protection still applies."""
    return bool(ctx.cfg["replace"].get("brake_enabled", True))


def apply_brake(ctx: Context, new_corrupt: int) -> bool:
    """Set the safety brake if this run found suspiciously many new corrupt files."""
    if not brake_on(ctx):
        return False
    limit = ctx.cfg["replace"]["abort_if_new_corrupt_over"]
    if new_corrupt <= limit:
        return False
    msg = f"{new_corrupt} new corrupt files in one run (more than {limit}). Check your drives, then release the brake."
    set_brake(f"{dt.datetime.now():%Y-%m-%d %H:%M} Safety brake: {msg}\n")
    log.error("Safety brake: %s", msg)
    return True


def plan_replacements(con, ctx: Context, act: bool, limit: int | None = None,
                      budget: Budget | None = None, new_since: float | None = None,
                      before_checks: bool = False) -> list[dict]:
    if not getattr(ctx, "health_run", False):     # (a scan's two planning passes add up: run() sets this)
        ctx.health_waiting, ctx.health_keys = {}, {}
    try:
        return _plan_replacements(con, ctx, act, limit, budget, new_since, before_checks)
    finally:
        if act and new_since is None:     # the latest Auto-replace scan's waits, for the Dashboard (none: cleared;
            _save_health_waits(ctx.health_waiting)    # a New files only run sees only some files: kept as they were)


class _StopFreshCheck:
    """While a fresh check runs before a replacement (the run's own thread is busy with it): Stop now, or a stop
    whose grace time is over, abandons it (proc.ABORT), as for any other check."""

    def __init__(self, ctx: Context, budget: Budget | None):
        self.ctx, self.budget = ctx, budget
        self.over, self.aborted, self.t = threading.Event(), False, None

    def __enter__(self):
        if self.budget is not None:
            self.t = threading.Thread(target=self._watch, name="framemedic-fresh-check", daemon=True)
            self.t.start()
        return self

    def _watch(self):
        grace = 60 * float(self.ctx.cfg["schedule"].get("grace_minutes", 3))
        since = None
        while not self.over.wait(0.5):
            if not self.budget.expired():
                continue
            since = since or time.monotonic()
            if stop_now_requested():
                self.ctx.stop_now.set()
            if (self.ctx.stop_now.is_set() or time.monotonic() - since >= grace) and not proc.ABORT.is_set():
                log.info("abandoning the check before a replacement; the file stays where it is")
                self.aborted = True
                proc.ABORT.set()
                return

    def __exit__(self, *exc):
        self.over.set()
        if self.t is not None:
            self.t.join()
        if self.aborted:
            proc.ABORT.clear()


def _plan_replacements(con, ctx: Context, act: bool, limit: int | None = None,
                       budget: Budget | None = None, new_since: float | None = None,
                       before_checks: bool = False) -> list[dict]:
    """Decide (and, if act, perform) up to `limit` replacements. When the budget expires it stops
    between files, never in the middle of one.

    Before anything is moved, the file must still be the one that was checked (same size and time) and
    a fresh check must find the damage again; otherwise it's queued for a full re-check instead. Files
    in folders without a connected Sonarr/Radarr are reported, or held in quarantine if the user chose
    that; they're never deleted."""
    cfg, rc = ctx.cfg, ctx.cfg["replace"]
    s = ctx.settings
    by_id = {c["id"]: c for c in s["connections"]}
    # a library folder holding the quarantine folder: originals would go where Sonarr/Radarr can see them
    held_libs = [settings_mod._real(r) for r in settings_mod.libraries_holding_quarantine(s)]
    limit = rc["max_per_run"] if limit is None else limit
    live = getattr(ctx, "live", None) or live_mod.NULL     # counts each replacement as it's made
    if act and brake_message():
        return [{"outcome": "braked", "note": "Automatic replacement is paused by the safety brake. "
                                              "Release it on the Dashboard once you've checked."}]
    waiting = ctx.health_waiting          # connection -> why its replacements wait (this run only)
    if act and cfg["smart"].get("enabled") and cfg["smart"].get("pause_replacements_if_failing"):
        bad = _failing_drive(con, ctx)
        if bad:
            return [{"outcome": "braked", "note": f"Replacements paused: {drives.why_paused(bad)}"}]
    if act:
        sig_brake = signature_brake(con, ctx)
        if sig_brake:
            return [{"outcome": "braked", "note": sig_brake}]
    agecut = now() - 3600 * rc["min_age_hours"]
    open_keys = {r[0] for r in con.execute(
        "SELECT pkey FROM actions WHERE status IN ('pending','failed','in_progress','held')")}
    paused_keys = {r[0] for r in con.execute("SELECT pkey FROM actions WHERE status='needs_attention'")}
    cands = [r for r in con.execute(
        f"SELECT * FROM files WHERE verdict='corrupt' AND {SETTLED_SQL} "
        "AND queued IS NULL AND (COALESCE(hash_again, 0)=0 OR probe_status='corrupt' OR deep_status='corrupt' OR "
        "user_override='replace') AND "              # (a finding that's due to be read again waits for that)
        "(imported IS NULL OR (imported=2 AND user_override='replace')) "
        "ORDER BY (user_override IS NULL), mtime DESC", (agecut,))
        if r["pkey"] not in open_keys and (r["pkey"] not in paused_keys or r["user_override"] == "replace")
        and (new_since is None or is_new_row(r, new_since) or r["user_override"] == "replace")]
    per_day = int(rc.get("max_per_day", 10))
    today = con.execute("SELECT COUNT(*) FROM actions WHERE auto_attempt > ?", (now() - 86400,)).fetchone()[0]
    # new copies still waiting for their own check are never picked (they're judged by the follow-up)
    awaiting = {key_of(r[0]) for r in con.execute("SELECT new_path FROM actions WHERE status='replaced' "
                                                   "AND new_path IS NOT NULL")}
    cands = [r for r in cands if r["pkey"] not in awaiting or r["user_override"] == "replace"]
    # files you restored from quarantine, by content (so also after a rename): only your own mark replaces them again
    restored = store.restored_ids(con)
    if restored:
        _note_earlier_restores(con, cands, restored, budget)
    stamp = dt.date.today().isoformat()
    outcomes: list[dict] = []
    done = 0
    if act and not before_checks and any(settings_mod.doubled_folders(s)):        # (once per scan: it plans twice)
        n = sum(owner == "" and settings_mod.in_doubled(s, hits)
                for owner, hits in map(settings_mod.owner_lookup(s), [f["path"] for f in cands]))
        if n:
            log.warning("%d corrupt file%s replaced: %s library folder is listed more than once under Connections (the "
                        "Dashboard says what to do)", n, *(("s aren't", "their") if n != 1 else (" isn't", "its")))
    turns = _LongReads(con, budget) if act and before_checks else None
    if turns:                            # (stable: of those that need a long read, the one that waited longest first)
        cands.sort(key=lambda f: 0 if f["user_override"] == "replace" else f["fresh_left"] or 0)
    for f in cands:
        if act and budget is not None and budget.expired():
            outcomes.append({"path": f["path"], "outcome": "deferred", "note": "paused: continues next run"})
            continue
        if done >= limit:
            outcomes.append({"path": f["path"], "outcome": "deferred", "note": "per-run limit reached"})
            continue
        if act and f["user_override"] != "replace" and today >= per_day:
            outcomes.append({"path": f["path"], "outcome": "deferred",
                             "note": f"daily limit reached ({per_day} automatic replacements in 24 hours)"})
            continue
        reason = f["probe_detail"] if f["probe_status"] == "corrupt" else (
            f["deep_detail"] if f["deep_status"] == "corrupt" else (f["hash_detail"] or "marked by you"))
        # who owns it is decided from today's folders: if any folder it's in isn't connected, it isn't
        conn_id, holders = settings_mod.owner_lookup(s)(f["path"])
        conn = by_id.get(conn_id or "")
        o = {"path": f["path"], "reason": reason, "service": ctx.conn_name(conn_id) if conn else "folder"}
        if conn_id is None:
            outcomes.append({**o, "outcome": "skipped", "note": "not in any of today's library folders"})
            continue
        if settings_mod.in_quarantine(s, f["path"]):
            outcomes.append({**o, "outcome": "skipped", "note": "it's in a quarantine folder"})
            continue
        if held_libs and any(settings_mod._inside(settings_mod._real(f["path"]), r) for r in held_libs):
            outcomes.append({**o, "outcome": "skipped", "note": "its library folder holds the quarantine folder; "
                                                                 "move that out first"})
            continue
        if key_of(f["path"]) in tdarr_busy(ctx):
            outcomes.append({**o, "outcome": "skipped", "note": "Tdarr is working on it; replaced once it's done"})
            continue
        if not _unchanged(f, o, outcomes):
            continue
        if restored and f["user_override"] != "replace":
            q = quick_id(f["path"])
            if q in restored:
                store.note_restored(con, f["pkey"], True)
                con.commit()
            if q is None or q in restored:           # (can't tell: left alone, in case it's one of them)
                outcomes.append({**o, "outcome": "skipped", "note": RESTORED_NOTE if q else UNREADABLE_NOTE})
                continue
        if not settings_mod.connected(conn):
            twice = settings_mod.in_doubled(s, holders)     # (only reported, whatever you chose for folders without one)
            if act and rc.get("without_arr") == "quarantine" and not twice:
                qid = _still_same_and_broken(con, ctx, f, o, outcomes, budget, restored, turns)
                if not qid or not _still_wanted(con, f, o, outcomes):
                    continue
                res = hold_one(con, ctx, f, reason, stamp, auto=f["user_override"] != "replace", checked_qid=qid)
                if not res.get("not_attempted"):          # counted only once it reached the move
                    done += 1
                    today += f["user_override"] != "replace"
                outcomes.append({**o, **res, "attempted": not res.get("not_attempted")})
                if res.get("outcome") == "replaced":
                    live.replaced_one()
            else:
                why = "its folder is listed more than once under Connections" if twice else \
                    "no Sonarr/Radarr connection for this folder"
                outcomes.append({**o, "outcome": "reported", "note": f"not replaced: {why} (report only)"})
            continue
        arr = ctx.arrs.get(conn_id)
        if not arr:
            outcomes.append({**o, "outcome": "needs_attention",
                             "note": "no working Sonarr/Radarr connection for this library (check its API key)"})
            continue
        why = _health_gate(ctx, arr)
        if why:                           # nothing is moved while it couldn't fetch a new copy; next run tries again
            outcomes.append({**o, "outcome": "deferred", "note": f"{arr.name} reports {why}; replacements wait"})
            if act:
                w = waiting.setdefault(conn_id, {"name": arr.name, "why": why, "count": 0, "at": now()})
                keys = ctx.__dict__.setdefault("health_keys", {}).setdefault(conn_id, set())
                keys.add(f["pkey"])
                w["count"] = len(keys)            # (files, not passes: a scan plans twice)
            continue
        try:
            m = arr.match(f["path"])
        except ApiError as e:
            outcomes.append({**o, "outcome": "error", "note": str(e)})
            continue
        if m and not m.get("ambiguous") and not m.get("size"):
            o.update(outcome="needs_attention", note=f"{arr.name}'s record has no file size to compare; not "
                                                     "touching it")
            outcomes.append(o)
            continue
        if m and m.get("ambiguous"):
            o.update(outcome="needs_attention", note=f"more than one {arr.name} record matches this file "
                                                     "(check the folder mappings); not touching it")
            outcomes.append(o)
            continue
        if not m:
            o.update(outcome="needs_attention", note=f"file is not tracked by {arr.name}; replace it by hand")
            outcomes.append(o)
            if act and not con.execute("SELECT 1 FROM actions WHERE pkey=? AND status='needs_attention' AND note=?",
                                       (f["pkey"], o["note"])).fetchone():         # (said once, not every scan)
                _record(con, f, None, conn_id, reason, None, "needs_attention", 0, o["note"])
            continue
        if int(m["size"]) != int(f["size"] or 0):
            o.update(outcome="needs_attention",
                     note=f"{arr.name}'s record says {m['size']:,} bytes but the file has {f['size']:,}; "
                          "not touching it until they agree")
            outcomes.append(o)
            continue
        o["label"] = m["label"]
        item_key = f"{conn_id}:{','.join(map(str, sorted(m['item_ids'])))}"
        try:
            if any(i in arr.queued_ids() for i in m["item_ids"]):
                outcomes.append({**o, "outcome": "skipped", "note": "something for it is already in the download queue"})
                continue
        except ApiError as e:
            outcomes.append({**o, "outcome": "error", "note": f"queue check failed: {e}"})
            continue
        if f["user_override"] != "replace" and con.execute(
                "SELECT 1 FROM actions WHERE item_key=? AND status='needs_attention'", (item_key,)).fetchone():
            outcomes.append({**o, "outcome": "skipped", "note": "paused: an earlier replacement of this item needs "
                                                                "your review (Replacements page)"})
            continue
        strikes = con.execute("SELECT COUNT(*) FROM actions WHERE item_key=? AND status NOT IN ('restored','rolled_back') "
                              "AND imported IS NULL", (item_key,)).fetchone()[0]
        if strikes >= rc["max_strikes"] and f["user_override"] != "replace":     # (asked for by you: goes ahead)
            o.update(outcome="needs_attention",
                     note=f"replaced {strikes} times already and still bad; not trying again automatically")
            outcomes.append(o)
            if act:
                _record(con, f, m, conn_id, reason, None, "needs_attention", strikes + 1, o["note"], item_key)
            continue
        if not act:
            done += 1
            outcomes.append({**o, "outcome": "would_replace",
                             "note": f"would quarantine, delete {arr.name} file #{m['file_id']} and search"
                                     + (" (and blocklist the bad release when it's clearly the one)" if strikes or
                                        (cfg.get("arr") or {}).get("blocklist_first", True) else "")})
            continue
        qid = _still_same_and_broken(con, ctx, f, o, outcomes, budget, restored, turns)
        if not qid or not _still_wanted(con, f, o, outcomes):
            continue
        res = replace_one(con, ctx, arr, f, m, conn_id, reason, item_key, strikes, stamp,
                          auto=f["user_override"] != "replace", checked_qid=qid, budget=budget)
        if f["user_override"] == "replace" and not res.get("not_attempted"):
            last = con.execute("SELECT status, stage FROM actions WHERE pkey=? ORDER BY id DESC LIMIT 1",
                               (f["pkey"],)).fetchone()
            if last and tuple(last) == ("needs_attention", "quarantining"):
                # the move left both copies: your mark is used up, so it isn't copied to quarantine again every scan
                store.set_override(con, f["pkey"], None)
        if not res.get("not_attempted"):  # counted against the limits once it reached the move, whatever followed
            done += 1
            today += f["user_override"] != "replace"
        outcomes.append({**o, **res, "attempted": not res.get("not_attempted")})
        if res.get("outcome") == "replaced":
            live.replaced_one()
    return outcomes


def _note_earlier_restores(con, cands, restored: set, budget: Budget | None = None) -> None:
    """Results from before 0.4.2 have no note that the file is one you restored: added here, whatever the limits
    let this scan do. Only likely ones are read (where one was put back, or by the deep check's fingerprint); any
    other is noted when planning gets to it."""
    keys = {r[0] for r in con.execute("SELECT pkey FROM actions WHERE status='restored' AND imported IS NULL")}
    for f in cands:
        if f["user_override"] == "replace" or \
                f["restored_check"] == max(f["deep_at"] or 0, f["probe_at"] or 0):        # (noted, and still holds)
            continue
        if budget is not None and budget.expired():
            return
        if (f["pkey"] in keys or f["local_deep_qid"] in restored or ".restored" in os.path.basename(f["path"])) \
                and quick_id(f["path"]) in restored:
            store.note_restored(con, f["pkey"], True)
            con.commit()                 # (each at once: the window isn't kept waiting while the next one is read)


def _still_wanted(con, f, o, outcomes) -> bool:
    """Read the file's row again right before acting: you may have queued a re-check, marked it fine,
    or it may have been re-checked while the fresh check ran."""
    r = con.execute("SELECT queued, user_override, verdict FROM files WHERE pkey=?", (f["pkey"],)).fetchone()
    if not r or r["queued"] or r["user_override"] == "ignore" or r["verdict"] != "corrupt":
        outcomes.append({**o, "outcome": "skipped", "note": "it was queued, marked or re-checked meanwhile; "
                                                            "nothing was done"})
        return False
    return True


def _unchanged(f, o, outcomes) -> bool:
    """The file on disk is still the one that was checked (same size and modification time)."""
    try:
        st = os.stat(f["path"])
    except OSError as e:
        outcomes.append({**o, "outcome": "skipped", "note": f"can't read the file right now ({e.strerror}); "
                                                            "trying again next run"})
        return False
    if st.st_size != f["size"] or abs(st.st_mtime - (f["mtime"] or 0)) > 1:
        outcomes.append({**o, "outcome": "skipped", "note": "the file changed since it was checked; it's "
                                                            "checked again before anything happens"})
        return False
    return True


UNREADABLE_NOTE = "can't read the file right now; trying again next run"
RESTORED_NOTE = "you restored this file from quarantine, so it's replaced only if you mark it: Replace on next run"


def _still_same_and_broken(con, ctx, f, o, outcomes, budget=None, restored=(), turns=None):
    """Fresh evidence before anything is moved: the file must be unchanged since it was checked, and a
    new check must find the damage again (unless you marked it for replacement yourself). Returns the
    fingerprint of the very file the fresh check read (the only one that may then be moved), or False. Told to
    stop meanwhile: nothing is moved, and the next run starts over with this file."""
    try:
        with _StopFreshCheck(ctx, budget):
            qid = _fresh_check(con, ctx, f, o, outcomes, turns)
    except proc.Aborted:
        qid = None
        if turns is not None:
            turns.cut_off(f["pkey"], budget)
    except OSError as e:                         # (ffmpeg or ffprobe couldn't be started)
        log.warning("NOT replaced, its fresh check couldn't run (%s): %s", e, f["path"])
        outcomes.append({**o, "outcome": "skipped", "note": f"the check before replacing it couldn't run "
                                                            f"({e.strerror or e}); trying again next run"})
        return False
    if qid is None or (qid and budget is not None and budget.expired()):
        outcomes.append({**o, "outcome": "deferred", "note": "paused: continues next run"})
        return False
    if qid and qid in restored and f["user_override"] != "replace":
        outcomes.append({**o, "outcome": "skipped", "note": RESTORED_NOTE})
        return False
    return qid


def _fresh_check(con, ctx, f, o, outcomes, turns=None):
    if not _unchanged(f, o, outcomes):
        return False
    qid = quick_id(f["path"])               # taken before the fresh check: the file it is about to read
    if not qid:
        outcomes.append({**o, "outcome": "skipped", "note": UNREADABLE_NOTE})
        return False
    if f["user_override"] == "replace":
        return qid
    p = checks.probe(ctx.cfg, f["path"])
    fresh = p
    found_at = _found_at(f)
    full = _only_full_read(f) is not None
    if p["status"] in ("ok", "suspect"):
        if _only_full_read(f):
            # only reading the whole file showed it: samples would most likely miss it, so it's read again
            return _full_read_again(con, ctx, f, p, qid, o, outcomes, turns)
        fresh = checks.deep_check(ctx.cfg, f["path"], p["duration"], p["info"], True, *found_at)
    if fresh["status"] == "corrupt" and fresh.get("basis") == "errors":
        n = checks.confirm_errors(ctx.cfg, f["path"], p["duration"], p["info"]["video_index"], info=p["info"],
                                  at=found_at[0] if found_at else ())
        if n is not None and n >= ctx.cfg["thresholds"]["deep_errors_suspect"]:
            log.info("fresh check and a plain CPU decode (%d errors) confirm the damage: %s", n, f["path"])
            return _same_after_check(f, qid, o, outcomes)
        fresh = {"status": "not confirmed by a plain CPU decode (" +
                 ("it couldn't read the file" if n is None else f"{n} errors") + ")"}
    elif fresh["status"] == "corrupt":
        log.info("fresh check confirms the damage before replacing: %s", f["path"])
        return _same_after_check(f, qid, o, outcomes)
    if full and p["status"] in ("ok", "suspect"):
        return _full_read_again(con, ctx, f, p, qid, o, outcomes, turns)
    return _not_confirmed(con, f, fresh["status"], o, outcomes)


# known to be corrupt before a re-check that isn't over yet (see run_checks: not a new find)
KNOWN_SQL = ("(COALESCE(verdict_before, '')='corrupt' AND (COALESCE(queued, '')='rechecking' OR "
             "(COALESCE(hash_again, 0)=1 AND COALESCE(hash_status, '') IN ('corrupt','suspect')))) OR "
             # (or found by an earlier full read alone, which still has to be done here)
             "(COALESCE(hash_again, 0)=1 AND COALESCE(hash_status, '')='corrupt' AND "
             "COALESCE(probe_status, '')!='corrupt' AND COALESCE(deep_status, '')!='corrupt')")


def _only_full_read(f) -> bool | None:
    """Did reading the whole file find damage? True: only that did; False: another check as well; None: no."""
    keys = f.keys() if hasattr(f, "keys") else f
    if "hash_status" not in keys or f["hash_status"] != "corrupt":
        return None
    return "corrupt" not in (f["probe_status"], f["deep_status"])


class _LongReads:
    """Whole files that have to be read again before a scan's checks. They get up to a quarter of the time it has, so
    the checks always get their turn; and about once a week one that needs longer (or that was cut off when it went
    first) goes first as well, so it isn't put off for ever where the checks fill every scan. One that had such a turn
    lets the others go before it. (files.fresh_left: when a file's turn was; the counter: when the last one was.)"""

    def __init__(self, con, budget: Budget | None):
        self.con = con
        self.left = (budget.deadline - now()) / 4 if budget is not None and budget.deadline is not None else None
        self.last = store.counter(con, "long_read")
        self.had_turn = 0 <= now() - self.last < 7 * DAY
        self.turn = None                 # (file, what its fresh_left was): marked, but not read yet

    def first(self, f) -> bool:
        """Does this one go before the checks?"""
        if self.left is None:
            return True
        need = (f["size"] or 0) / SLOW_READ
        since = now() - (f["fresh_left"] or 0)           # (below 0: marked while the PC's clock was ahead)
        if not 0 <= since < 7 * DAY and need <= self.left:
            self.left -= need
            return True
        if self.had_turn or 0 <= since < 14 * DAY:
            return False
        self.had_turn, self.left, self.turn = True, 0.0, (f["pkey"], f["fresh_left"])
        store.set_counter(self.con, "long_read", now())
        self._mark(f["pkey"], now())
        return True

    def used(self, pkey: str) -> None:
        if self.turn and self.turn[0] == pkey:
            self.turn = None

    def cut_off(self, pkey: str, budget: Budget | None) -> None:
        """Its read ended early: by the end of the scan, or by you (then it keeps its place)."""
        if budget is not None and budget.reason == "user":
            self.give_back()
        else:
            self.used(pkey)
            self._mark(pkey, now())

    def give_back(self) -> None:
        """A turn that wasn't used after all."""
        if self.turn:
            store.set_counter(self.con, "long_read", self.last)
            self._mark(*self.turn)
            self.turn = None

    def _mark(self, pkey: str, when: float | None) -> None:
        self.con.execute("UPDATE files SET fresh_left=? WHERE pkey=?", (when, pkey))
        self.con.commit()


SLOW_READ = 30e6         # bytes a second: a careful guess for a busy drive read in the background


def _full_read_again(con, ctx, f, p, qid, o, outcomes, turns=None):
    """Damage a checksum's full read found: reading the whole file once more must find the same (unwritten data or
    a missing end again, or the same changed checksum as before)."""
    if turns is not None and not turns.first(f):
        outcomes.append({**o, "outcome": "deferred", "note": "the whole file has to be read again first: when a scan "
                                                             "has time left after its checks, or when its turn comes "
                                                             "(one long file a week)"})
        return False
    again = checks.full_read(ctx.cfg, f["path"], p["duration"], p["info"])
    if turns is not None:
        turns.used(f["pkey"])
    changed = bool(f["hash"] and "hash" in again and again["hash"] != f["hash"])
    if f["hash_status"] and "hash" in again:         # (this result now stands, whatever it is)
        _apply_fingerprint(con, f, again, ctx.cfg.get("fingerprint") or {})
        con.commit()
    if again["status"] == "corrupt" or (
            changed and "bitrot" in (f["hash_detail"] or "") and f["hash_seen"] in (None, again["hash"])
            and (ctx.cfg.get("fingerprint") or {}).get("changed_verdict") == "corrupt"):
        log.info("reading the whole file again confirms the damage before replacing: %s", f["path"])
        return _same_after_check(f, qid, o, outcomes)
    return _not_confirmed(con, f, again["status"], o, outcomes)


def _not_confirmed(con, f, status, o, outcomes):
    con.execute("UPDATE files SET queued='recheck', queued_at=? WHERE pkey=?", (now(), f["pkey"]))
    con.commit()
    outcomes.append({**o, "outcome": "skipped",
                     "note": f"a fresh check didn't confirm the damage ({status}); it gets a full "
                             "check again instead of being replaced"})
    log.warning("NOT replaced, fresh check came back %s: %s", status, f["path"])
    return False


def _same_after_check(f, qid, o, outcomes):
    """The file at the path is still the one the fresh check read (nothing took its place meanwhile)."""
    if not _unchanged(f, o, outcomes):          # (it notes why)
        return False
    if quick_id(f["path"]) != qid:
        outcomes.append({**o, "outcome": "skipped", "note": "the file changed while it was being checked; it's "
                                                            "checked again before anything happens"})
        return False
    return qid


def _still_the_checked_file(con, f, checked_qid) -> str | None:
    """Right before a move: why the file at the path must not be moved now, or None. It must still be the file
    the fresh check confirmed (same fingerprint, size and time), and still wanted (no re-check asked for,
    not marked to keep, still judged corrupt)."""
    try:
        st = os.stat(f["path"])
        fk = f.keys() if hasattr(f, "keys") else f
        same = bool(checked_qid and quick_id(f["path"]) == checked_qid
                    and ("size" not in fk or f["size"] is None or st.st_size == f["size"])
                    and ("mtime" not in fk or not f["mtime"] or abs(st.st_mtime - f["mtime"]) <= 1))
    except OSError:
        same = False
    if not same:
        return "the file changed since its fresh check; nothing was moved"
    r = con.execute("SELECT queued, user_override, verdict FROM files WHERE pkey=?", (f["pkey"],)).fetchone()
    fk = f.keys() if hasattr(f, "keys") else f
    was_marked = "user_override" in fk and f["user_override"] == "replace"
    if r is not None and (r["queued"] or r["user_override"] == "ignore" or r["verdict"] != "corrupt"
                          or (was_marked and r["user_override"] != "replace")):
        return "you asked for a re-check, marked it to keep or withdrew your mark meanwhile; nothing was moved"
    return None


def unique_path(p: str) -> str:
    """p, or "name (2).ext", "name (3).ext"... if something is already there: a quarantine destination
    always belongs to one replacement only."""
    if not os.path.exists(p) and not os.path.exists(p + ".json"):
        return p
    base, ext = os.path.splitext(p)
    n = 2
    while os.path.exists(f"{base} ({n}){ext}") or os.path.exists(f"{base} ({n}){ext}.json"):
        n += 1
    return f"{base} ({n}){ext}"


def signature(detail: str | None) -> str:
    """A decode-error message with the specifics (addresses, numbers, paths) taken out, so the same kind of
    message from different files compares equal."""
    import re
    d = detail or ""
    m = re.search(r"decode errors e\.g\. (.*)$", d)
    d = m.group(1) if m else d
    d = re.sub(r"\((unwritten|missing) data\b[^)]*\)", "", d)          # (worded differently before 0.4.2)
    d = re.sub(r"0x[0-9a-fA-F]+|[0-9a-fA-F]{8,}", "#", d)
    d = re.sub(r"\d+(\.\d+)?", "#", d)
    return re.sub(r"\s+", " ", d).strip().lower()[:160].rstrip()


def signature_brake(con, ctx: Context) -> str:
    """Before anything is replaced: if enough files (3 by default) are flagged only for error messages and the
    messages are the same kind, that can be a checking problem as well as a damaged batch of files, so a person
    looks first. Put on the safety brake (once per kind of message: releasing the brake accepts that kind). Files you
    restored count as well, but alone they don't set it off: they aren't replaced anyway."""
    if not brake_on(ctx):
        return ""
    need = max(2, int(ctx.cfg["replace"].get("brake_same_message_files", 3) or 3))
    # (by the fingerprint the deep check kept; without one it could be any file, and counts as one to replace)
    rows = con.execute("SELECT pkey, deep_detail, COALESCE(local_deep_qid IN (SELECT quarantine_qid FROM actions "
                       "WHERE status='restored' AND imported IS NULL AND quarantine_qid IS NOT NULL), 0) AS restored "
                       "FROM files "
                       "WHERE verdict='corrupt' AND deep_status='corrupt' "
                       "AND deep_detail GLOB '[0-9]* decode errors*' AND user_override IS NULL "
                       "AND imported IS NULL").fetchall()
    groups: dict[str, int] = {}
    to_replace = set()
    for r in rows:
        sig = signature(r["deep_detail"])
        if sig:
            groups[sig] = groups.get(sig, 0) + 1
            if not r["restored"]:
                to_replace.add(sig)
    ack = set(brake_acknowledged())
    for sig, n in sorted(groups.items(), key=lambda kv: -kv[1]):
        if n >= need and sig not in ack and sig in to_replace:
            msg = (f"{n} files flagged only for the same error message: a damaged batch or a checking problem. "
                   "Look at a few of them, then release the brake.")
            set_brake(f"{dt.datetime.now():%Y-%m-%d %H:%M} Safety brake: {msg}\nsignature: {sig}\n")
            log.error("Safety brake: %s (\"%s\")", msg, sig[:90])
            return "Safety brake: " + msg
    return ""


def brake_acknowledged() -> list[str]:
    """Kinds of error message you accepted by releasing a brake, for 30 days."""
    p = os.path.join(paths.sub("state"), "brake-accepted.json")
    try:
        with open(p, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if isinstance(data, list):                # beta.3 kept a plain list: those count from today
        data = {sig: now() for sig in data}
        _write_accepted(data)
    return [sig for sig, t in data.items() if now() - float(t) < 30 * 86400]


def _write_accepted(data: dict) -> None:
    import tempfile
    d = paths.sub("state")
    fd, tmp = tempfile.mkstemp(prefix="brake-accepted-", suffix=".tmp", dir=d)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, os.path.join(d, "brake-accepted.json"))


def _arr_changed(arr, m, f) -> str:
    """Ask Sonarr/Radarr again just before deleting. Returns why not to go ahead, or ""."""
    try:
        if hasattr(arr, "file_record"):
            rec = arr.file_record(m["file_id"])
            if rec is None:
                return f"{arr.name} no longer has that file record"
            if not isinstance(rec, dict):
                return f"couldn't confirm with {arr.name} (its answer couldn't be read)"
            p = arr.to_local(rec.get("path") or "") if hasattr(arr, "to_local") else rec.get("path") or ""
            size = rec.get("size")
            if os.path.normpath(p) != os.path.normpath(f["path"]) or not isinstance(size, int) \
                    or size != int(f["size"] or 0) \
                    or rec.get("id") != m["file_id"] \
                    or rec.get("seriesId" if getattr(arr, "kind", "") == "sonarr" else "movieId") not in \
                    (m["parent_id"], None if getattr(arr, "kind", "") == "radarr" else m["parent_id"]):
                return f"{arr.name}'s record changed (another file, size or item)"
            if getattr(arr, "kind", "") == "sonarr" and hasattr(arr, "call"):
                eps = arr.call("GET", "/episode", seriesId=m["parent_id"])     # every episode now on this file
                if not isinstance(eps, list) or any(not isinstance(e, dict) for e in eps):
                    return f"couldn't confirm with {arr.name} (its episode list couldn't be read)"
                on_file = [e.get("id") for e in eps if e.get("episodeFileId") == m["file_id"]]
                if sorted(on_file) != sorted(set(m["item_ids"])) or len(on_file) != len(set(on_file)):
                    return f"{arr.name}'s episodes for this file changed"
                for i in m["item_ids"]:                # each episode still belongs to this series and this file
                    ep = arr.call("GET", f"/episode/{i}")
                    if not isinstance(ep, dict) or ep.get("id") != i or ep.get("seriesId") != m["parent_id"] \
                            or ep.get("episodeFileId") != m["file_id"]:
                        return f"{arr.name}'s episodes for this file changed"
            if getattr(arr, "kind", "") == "radarr" and hasattr(arr, "call"):
                mv = arr.call("GET", f"/movie/{m['parent_id']}")     # the movie still owns exactly this file
                mf = (mv.get("movieFile") or {}) if isinstance(mv, dict) else {}
                if not isinstance(mv, dict) or mv.get("id") != m["parent_id"] or not mv.get("hasFile") \
                        or not isinstance(mf, dict) or mf.get("id") != m["file_id"] \
                        or mf.get("movieId") not in (None, m["parent_id"]):
                    return f"{arr.name}'s movie for this file changed"
        if hasattr(arr, "queued_ids"):
            if hasattr(arr, "_queue"):
                arr._queue = None                 # fetch the queue again, not the copy from earlier
            if any(i in arr.queued_ids() for i in m["item_ids"]):
                return "something for it started downloading meanwhile"
    except ApiError as e:
        return f"couldn't confirm with {arr.name} ({e})"
    return ""


def hold_one(con, ctx, f, reason, stamp, auto: bool = False, checked_qid: str | None = None) -> dict:
    """No Sonarr/Radarr to replace it: move the file into quarantine and leave it there (never deleted).
    Only the file the fresh check confirmed (checked_qid) is ever moved."""
    why = _still_the_checked_file(con, f, checked_qid or quick_id(f["path"]))
    if why:
        log.warning("NOT held: %s: %s", why, f["path"])
        return {"outcome": "skipped", "note": why, "not_attempted": True}
    qpath = unique_path(quarantine_path_for(ctx.cfg, f["path"], stamp))
    # recorded before the move, so an interruption can always be finished or undone
    aid = _record(con, f, None, "", reason, qpath, "in_progress", 1, "", f"hold:{f['pkey']}", stage="quarantining")
    con.execute("UPDATE actions SET quarantine_qid=? WHERE id=?", (checked_qid or quick_id(f["path"]), aid))
    con.commit()                        # which file is being moved, recorded before the move
    why = _still_the_checked_file(con, f, checked_qid or quick_id(f["path"]))   # once more, right before the move
    if why:
        con.execute("DELETE FROM actions WHERE id=?", (aid,))   # nothing was done: no record, no attempt
        con.commit()
        return {"outcome": "skipped", "note": why, "not_attempted": True}
    if auto:
        con.execute("UPDATE actions SET auto_attempt=? WHERE id=?", (now(), aid))
        con.commit()
    try:
        mark_quarantine_dir(ctx.cfg, qpath)
        safe_move(f["path"], qpath, expect_qid=checked_qid or quick_id(f["path"]))
    except SourceNotRemoved as e:
        return _move_incomplete(con, aid, qpath, e)
    except OSError as e:
        con.execute("UPDATE actions SET status='rolled_back', note=?, updated=? WHERE id=?",
                    (f"could not move it to quarantine: {e}", now(), aid))
        con.commit()
        return {"outcome": "error", "note": f"could not move it to quarantine: {e}"}
    _write_note(con, aid, qpath, {"original_path": f["path"], "reason": reason, "held": True,
                                  "quarantined": dt.datetime.now().isoformat(timespec="seconds")})
    note = "held in quarantine: no Sonarr/Radarr to replace it. Restore it, or replace it yourself"
    con.execute("UPDATE actions SET status='held', stage='held', note=?, updated=? WHERE id=?", (note, now(), aid))
    con.execute("DELETE FROM files WHERE pkey=?", (f["pkey"],))
    con.commit()
    log.warning("HELD in quarantine %s -> %s (%s)", f["path"], qpath, reason)
    refresh_media(ctx, f["path"])
    return {"outcome": "held", "note": note}


def replace_one(con, ctx, arr, f, m, conn_id, reason, item_key, strikes, stamp, auto: bool = False,
                checked_qid: str | None = None, budget: Budget | None = None) -> dict:
    """One replacement as a journaled sequence: quarantine -> (blocklist) -> delete in Sonarr/Radarr ->
    search. The stage is saved before each step so an interruption can be rolled back or finished.
    Sonarr/Radarr is only ever asked to delete a record whose file is already safely in quarantine."""
    qpath = unique_path(quarantine_path_for(ctx.cfg, f["path"], stamp))
    checked_qid = checked_qid or quick_id(f["path"])  # the file the fresh check confirmed: the only one that moves
    grab = None
    # blocklist the download it came from: from the first replacement if you chose that, always from the second
    blocklist = bool(strikes) or bool((ctx.cfg.get("arr") or {}).get("blocklist_first", True))
    sab_note = None
    if blocklist:                       # which download is it? looked up while the file is still in place
        try:
            grab = arr.find_grab(f["path"], m["parent_id"], m["item_ids"], m.get("file_id")) \
                if hasattr(arr, "find_grab") else (
                    "legacy" if hasattr(arr, "blocklist_release_of") else "this connection can't blocklist")
            sab_note = download_note(ctx, grab)       # (SABnzbd's word on that download, if you connected it)
            # a first try never blocklists a pack: that would blocklist all its episodes and fetch them again
            if not strikes and isinstance(grab, dict) and hasattr(arr, "grab_has_other_items") \
                    and arr.grab_has_other_items(grab, m["parent_id"], m["item_ids"]):
                grab = "it came in a pack with other episodes, so it isn't blocklisted on a first try"
            # and only a file shown to be exactly what that download brought (otherwise the second try does it)
            if not strikes and isinstance(grab, dict):
                grab = _not_as_imported(f, grab) or grab
        except ApiError as e:
            grab = f"couldn't look up its download ({e}), so nothing was blocklisted"
    elif getattr(ctx, "sab", None) is not None and hasattr(arr, "find_grab"):
        try:                            # (only for SABnzbd's note: nothing is blocklisted on a first try here)
            sab_note = download_note(ctx, arr.find_grab(f["path"], m["parent_id"], m["item_ids"], m.get("file_id")))
        except ApiError:
            pass
    # still that file, and still wanted: something may have taken its place, or you may have changed your mind,
    # while Sonarr/Radarr was asked (no record and no attempt counted when it stops here)
    why = _still_the_checked_file(con, f, checked_qid)
    if why:
        log.warning("NOT replaced: %s: %s", why, f["path"])
        return {"outcome": "skipped", "note": why.replace("; nothing", " while Sonarr/Radarr was asked; nothing"),
                "not_attempted": True}
    if budget is not None and budget.expired():       # the last moment to stop: from here on it's finished
        return {"outcome": "deferred", "note": "paused: continues next run", "not_attempted": True}
    aid = _record(con, f, m, conn_id, reason, qpath, "in_progress", strikes + 1, "", item_key, stage="start")
    con.execute("UPDATE actions SET quarantine_qid=? WHERE id=?", (checked_qid, aid))
    con.commit()                        # which file is being moved, recorded before the move

    def set_stage(s):
        con.execute("UPDATE actions SET stage=?, updated=? WHERE id=?", (s, now(), aid))
        con.commit()

    def roll_back(msg):
        con.execute("UPDATE actions SET status='rolled_back', note=?, updated=? WHERE id=?", (msg, now(), aid))
        con.commit()
        return {"outcome": "error", "note": msg}

    note = [sab_note] if sab_note else []
    why = _still_the_checked_file(con, f, checked_qid)          # once more, right before the move
    if why:
        con.execute("DELETE FROM actions WHERE id=?", (aid,))   # nothing was done: no record, no attempt
        con.commit()
        return {"outcome": "skipped", "note": why, "not_attempted": True}
    if auto:
        con.execute("UPDATE actions SET auto_attempt=? WHERE id=?", (now(), aid))
        con.commit()
    try:
        set_stage("quarantining")
        mark_quarantine_dir(ctx.cfg, qpath)
        safe_move(f["path"], qpath, expect_qid=checked_qid)
        set_stage("quarantined")
    except SourceNotRemoved as e:
        return _move_incomplete(con, aid, qpath, e)
    except OSError as e:
        return roll_back(f"could not quarantine: {e}")
    if os.path.exists(f["path"]) or not os.path.exists(qpath):
        a = con.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()
        _put_back(con, a, "the move to quarantine didn't complete; nothing was deleted", ctx.cfg)
        con.commit()
        return {"outcome": "error", "note": "the move to quarantine didn't complete; nothing was deleted"}
    # right before the delete: the record must still be this file, nothing may have started downloading,
    # and nothing may have arrived at the original path (Sonarr/Radarr would delete that instead)
    changed = _arr_changed(arr, m, f) or ("a file appeared at the original path" if os.path.exists(f["path"]) else "")
    if changed == "a file appeared at the original path":
        con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                    (f"{changed}; nothing was deleted and the original stays in quarantine", now(), aid))
        con.commit()
        return {"outcome": "skipped", "note": f"{changed}; nothing was deleted"}
    if changed:
        a = con.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()
        r = _put_back(con, a, f"{changed}; nothing was deleted", ctx.cfg)
        con.commit()
        return {"outcome": "skipped", "note": f"{changed}; nothing was deleted"
                + ("" if r == "rolled_back" else " (the original stays in quarantine)")}
    set_stage("deleting")                # journaled first: the last checks come after it, right before the delete
    changed = _arr_changed(arr, m, f) or _path_not_free(f["path"])
    if changed:
        con.execute("UPDATE actions SET status='needs_attention', stage='quarantined', note=?, updated=? WHERE id=?",
                    (f"{changed} right before the delete; nothing was deleted and the original stays in quarantine",
                     now(), aid))
        con.commit()
        return {"outcome": "skipped", "note": f"{changed}; nothing was deleted"}
    try:
        arr.delete_file(m["file_id"])
    except ApiError as e:
        refused = _definite_refusal(e)  # the server answered and certainly didn't delete
        if refused:
            set_stage("quarantined")    # (as before the delete: if the file can't go back now, the next run does it)
        a = con.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()
        if refused:
            r = _put_back(con, a, f"{arr.name} refused the delete ({e})", ctx.cfg)
            con.commit()
            return {"outcome": "error", "note": f"{arr.name} refused the delete ({e})"
                    + ("; file put back" if r == "rolled_back" else "; original kept in quarantine")}
        still = _record_still_there(arr, a)
        if still is None:
            con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                        (f"no answer from {arr.name} to the delete ({e}); the file is kept in quarantine", now(), aid))
            con.commit()
            return {"outcome": "error", "note": f"no answer from {arr.name}; file kept in quarantine"}
        if still:                       # the delete may still be on its way: don't put anything back yet
            con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                        (f"{arr.name} didn't confirm the delete ({e}) and still lists the file; the original is kept "
                         "in quarantine until you check", now(), aid))
            con.commit()
            return {"outcome": "error", "note": f"{arr.name} didn't confirm the delete; original kept in quarantine"}
        note.append(f"{arr.name} deleted its record (its answer was lost)")
    set_stage("deleted")
    if blocklist:                       # the exact bad download is blocklisted, so a different one is fetched
        # (only now its record is gone: a refused or unconfirmed delete blocklists nothing)
        try:
            if grab == "legacy":
                note.append(arr.blocklist_release_of(f["path"], m["parent_id"], m["item_ids"]))
            elif isinstance(grab, dict):
                note.append(arr.mark_failed(grab))
            else:
                note.append(grab or "couldn't identify its download, so nothing was blocklisted")
        except ApiError as e:
            note.append(f"blocklisting failed: {e}")
    _write_note(con, aid, qpath, {"original_path": f["path"], "service": arr.name, "label": m["label"],
                                  "reason": reason, "quarantined": dt.datetime.now().isoformat(timespec="seconds"),
                                  "ids": {k: m.get(k) for k in ("parent_id", "file_id", "item_ids")}})
    status = "pending"
    _note_unmonitored(con, ctx, aid, item_key, m)          # before monitoring them: what to put back afterwards
    try:
        arr.ensure_monitored(m["item_ids"])
        arr.search(m["item_ids"])
        note.append("search started")
    except ApiError as e:
        status = "needs_attention"
        note.append(f"its record was deleted, but starting the search failed: {e}")
    if strikes:
        note.append(f"bad copy #{strikes + 1} of this item - please check it")
    con.execute("UPDATE actions SET status=?, stage='searched', note=?, updated=? WHERE id=?",
                (status, "; ".join(note), now(), aid))
    con.execute("DELETE FROM files WHERE pkey=?", (f["pkey"],))
    con.commit()
    log.warning("QUARANTINED for replacement (%s) %s -> %s; %s", m["label"], f["path"], qpath, "; ".join(note))
    refresh_media(ctx, f["path"])
    return {"outcome": "replaced", "note": "; ".join(note), "action_id": aid, "strike": strikes + 1}


def notify_run(con, ctx, stats: dict, started: float) -> list[str]:
    """Send this scan's notification (counts only) if ntfy or Discord is on and something worth it happened.
    Never raises: a notification is never worth a failed scan."""
    n = ctx.settings.get("notify") or {}
    if not (n.get("ntfy_on") or n.get("discord_on")):
        return []
    try:
        from . import notify
        attention = con.execute("SELECT COUNT(*) FROM actions WHERE status='needs_attention' AND imported IS NULL "
                                "AND updated >= ?", (started,)).fetchone()[0]
        bad = [d for d in (getattr(ctx, "fresh_disks", None) or []) if isinstance(d, dict) and d.get("status") == "failing"]
        # one that isn't connected any more is told once, not every night until it's forgotten
        gone = smart.gone(con) if any(d.get("kind") == "missing" for d in bad) else []
        msg = notify.run_message(stats, attention, sum(d.get("kind") != "missing" for d in bad), n, len(gone),
                                 stats.get("mode") == "replace" and bool(_failing_drive(con, ctx)))
        sent = notify.send(ctx.settings, *msg) if msg else []
        if gone and n.get("on_drive", True) and any(line.endswith(": sent") for line in sent):
            smart.gone(con, told=True)
        return sent
    except Exception as e:                         # noqa: BLE001
        log.info("notification not sent: %s", e if isinstance(e, ApiError) else type(e).__name__)
        return []


def download_note(ctx, grab) -> str | None:
    """What SABnzbd's history says about the download a broken file came from (the grab Sonarr/Radarr recorded),
    as a few words for the replacement's note, or None. Never raises."""
    sab = getattr(ctx, "sab", None)
    if sab is None or not isinstance(grab, dict):
        return None
    try:
        r = sab.download_report(grab.get("downloadId"))
    except Exception as e:                         # noqa: BLE001
        log.info("SABnzbd: couldn't read its history (%s)", e if isinstance(e, ApiError) else type(e).__name__)
        return None
    if not r:
        return None
    if r["failed"]:
        return "SABnzbd marked its download failed"
    bits = (["SABnzbd had to repair its download"] if r["repaired"] else []) + \
        ([f"{r['missing']} article(s) were missing"] if r["missing"] else [])
    return "; ".join(bits) or None


def after_verified(con, ctx, a) -> None:
    """Once a new copy passed its check: what's recorded is committed first (never hold the database while
    another service is asked), then Bazarr searches its subtitles."""
    con.commit()
    bazarr_search(ctx, a)


def bazarr_search(ctx, a) -> bool:
    """Ask Bazarr to search subtitles for a replacement's series or movie, once its new copy passed its check.
    Only when there's one connected Sonarr (or Radarr): Bazarr's ids are that one's. Never raises."""
    bz = getattr(ctx, "bazarr", None)
    arr = ctx.arrs.get(a["service"]) if a["service"] else None
    if bz is None or arr is None or not a["parent_id"]:
        return False
    same_kind = [c for c in ctx.settings["connections"] if c.get("kind") == arr.kind and settings_mod.connected(c)]
    if len(same_kind) != 1:
        log.info("Bazarr: not asked for action %d: more than one %s, so its ids could be another's", a["id"],
                 arr.kind.capitalize())
        return False
    try:
        bz.search(arr.kind, a["parent_id"])
        log.info("action %d: Bazarr is searching subtitles for the new copy", a["id"])
        return True
    except Exception as e:                         # noqa: BLE001 - (never worth a failed step)
        log.info("Bazarr: couldn't ask it to search subtitles (%s)", e if isinstance(e, ApiError) else type(e).__name__)
        return False


def tdarr_busy(ctx) -> dict[str, str]:
    """{path key: path} of the files Tdarr's workers have open (asked at most once a minute). Empty when Tdarr isn't
    on or doesn't answer: Tdarr never stops a check it can't vouch for."""
    td = getattr(ctx, "tdarr", None)
    if td is None:
        return {}
    cache = ctx.__dict__.setdefault("_tdarr_busy", {"at": 0.0, "keys": {}})
    if now() - cache["at"] >= (600 if cache.get("err") else 60):    # (one that didn't answer: left a while)
        try:
            busy = td.busy_files()
            # only files in your library folders (decided from the text), and a believable number of them
            busy = {k: p for k, p in busy.items() if _under_a_library(ctx.cfg, p)}
            if len(busy) > 500:
                raise ApiError(f"it says {len(busy)} files are being worked on, which can't be right")
            cache["keys"] = busy
        except Exception as e:                     # noqa: BLE001
            if cache.get("err") != str(e):
                log.info("Tdarr: couldn't read what it's working on (%s)", e if isinstance(e, ApiError) else type(e).__name__)
            cache["err"], cache["keys"] = str(e), {}
        else:
            cache.pop("err", None)
        cache["at"] = now()
    return cache["keys"]


def note_tdarr_flows(con, ctx, paths: list[str], limit: int = 25, seconds: float = 60) -> int:
    """For broken files Tdarr transcoded: which flow did it, and when, kept with the file (shown in its Details).
    At most `limit` files and `seconds` in all; never raises."""
    td = getattr(ctx, "tdarr", None)
    if td is None or not paths:
        return 0
    noted, until = 0, now() + seconds
    try:
        for p in paths[:limit]:
            if now() > until:
                break
            row = con.execute("SELECT mtime FROM files WHERE pkey=?", (key_of(p),)).fetchone()
            if not row:
                continue
            try:
                note = td.flow_note(p, row[0])
            except Exception as e:                 # noqa: BLE001
                log.info("Tdarr: couldn't look up a file (%s)", e if isinstance(e, ApiError) else type(e).__name__)
                break
            if note:
                con.execute("UPDATE files SET tdarr_note=? WHERE pkey=?", (note, key_of(p)))
                noted += 1
        con.commit()
    except Exception as e:                         # noqa: BLE001 - (a note is never worth a failed run)
        log.info("Tdarr notes not saved: %s", type(e).__name__)
    return noted


def refresh_media(ctx, path: str) -> int:
    """Tell Plex/Jellyfin/Emby that `path`'s folder changed (a file moved out of it or back), so they rescan just
    that folder (replace.refresh_media_servers, on by default). Never raises: a server that doesn't answer
    changes nothing else. Returns how many servers were told."""
    if not (ctx.settings.get("replace") or {}).get("refresh_media_servers", True):
        return 0
    folder = os.path.dirname(path)
    told = 0
    down = ctx.__dict__.setdefault("_media_down", {})      # a server that didn't answer: left alone 10 minutes
    for kind, srv in getattr(ctx, "media_servers", []) or []:
        if not hasattr(srv, "refresh_folder") or now() - down.get(kind, 0) < 600:
            continue
        try:
            if srv.refresh_folder(folder):
                told += 1
        except Exception as e:                     # noqa: BLE001 - (never worth a failed step)
            down[kind] = now()
            log.info("%s: couldn't ask it to rescan a folder (%s)", MediaBrowser.NAMES.get(kind, "Plex"),
                     e if isinstance(e, ApiError) else type(e).__name__)
    return told


def progress_text(p: dict, arr_name: str) -> str:
    """One queue entry as a short line: "downloading 42%, about 12 min left", "import blocked (see Sonarr's
    queue)"."""
    state = p.get("state") or "downloading"
    if state in ("import blocked", "download failed", "downloading, with a warning", "download client unavailable",
                 "waiting to import, with a warning"):
        return f"{state} (see {arr_name}'s queue)"
    if state != "downloading":
        return state
    bits = [f"downloading {p['percent']}%" if isinstance(p.get("percent"), int) else "downloading"]
    left = p.get("left")
    if isinstance(left, int) and left > 0:
        bits.append(f"about {left // 3600} h {left % 3600 // 60} min left" if left >= 3600
                    else f"about {max(1, left // 60)} min left")
    return ", ".join(bits)


def replacement_progress(con, ctx) -> dict[int, str]:
    """{action id: how its download is getting on} for replacements waiting for their new copy, read from each
    Sonarr/Radarr's download queue now (queue_progress). Read only; a connection that can't be read is left
    out."""
    if not (ctx.cfg.get("arr") or {}).get("queue_progress", True):
        return {}
    by: dict[str, list] = {}
    for a in con.execute("SELECT id, service, item_ids FROM actions WHERE status='pending' AND imported IS NULL "
                         "AND service IS NOT NULL").fetchall():
        by.setdefault(a["service"], []).append(a)
    con.commit()
    out = {}
    for svc, acts in by.items():
        arr = ctx.arrs.get(svc)
        if not arr or not hasattr(arr, "queue_progress"):
            continue
        try:
            q = arr.queue_progress()
        except Exception as e:                     # (any connection's odd answer leaves only that one out)
            msg = str(e) if isinstance(e, ApiError) else type(e).__name__
            if _QUEUE_ERRORS.get(svc) != msg:      # logged when it changes, not every minute
                log.info("%s: its download queue couldn't be read (%s)", arr.name, msg)
            _QUEUE_ERRORS[svc] = msg
            continue
        _QUEUE_ERRORS.pop(svc, None)
        for a in acts:
            try:
                ids = [i for i in json.loads(a["item_ids"] or "[]") if isinstance(i, int)]
            except ValueError:
                ids = []
            p = next((q[i] for i in ids if i in q), None)
            out[a["id"]] = progress_text(p, arr.name) if p else f"not in {arr.name}'s download queue"
    return out


_QUEUE_ERRORS: dict[str, str] = {}


def release_groups(con) -> list[dict]:
    """The release groups behind broken files FrameMedic replaced (most first): how many, and which
    connections. Files you restored, or replacements undone, don't count."""
    out: dict = {}
    for a in con.execute("SELECT release_group, service FROM actions WHERE release_group IS NOT NULL "
                         "AND status NOT IN ('restored','rolled_back') AND imported IS NULL"):
        g = out.setdefault(a["release_group"].lower(), {"group": a["release_group"], "count": 0, "services": set()})
        g["count"] += 1
        if a["service"]:
            g["services"].add(a["service"])
    return sorted(out.values(), key=lambda g: (-g["count"], g["group"].lower()))


BROKEN_TAG = "framemedic-corrupt"


def sync_broken_tags(con, ctx, budget=None) -> int:
    """Tag the series/movies with a broken file, or a replacement under way, "framemedic-corrupt" in Sonarr/Radarr,
    and untag the rest (arr.tag_broken, off by default: it changes their data). A connection where a file couldn't
    be matched only gets tags added, never removed; one that errors is left alone (nothing added or removed).
    Connections to the same server are tagged together, once. Never from an imported database's results.
    Returns how many items changed."""
    if not (ctx.cfg.get("arr") or {}).get("tag_broken", False):
        return 0
    want: dict = {}
    partial: set = set()
    down: set = set()

    def out_of_time():                      # (asked without making a finished run look paused)
        if budget is None:
            return False
        before = budget.reason
        spent = budget.expired()
        budget.reason = before
        return spent
    for r in con.execute("SELECT path FROM files WHERE verdict='corrupt' AND imported IS NULL "
                         "AND COALESCE(user_override, '') <> 'ignore'").fetchall():
        if out_of_time():
            return 0                                   # (out of time: nothing half-done is sent)
        cid = settings_mod.owner_of(ctx.settings, r["path"])
        arr = ctx.arrs.get(cid) if cid else None
        if not arr or not hasattr(arr, "set_tag") or cid in down:
            continue
        try:
            m = arr.match(r["path"])
        except ApiError:
            partial.add(cid)
            down.add(cid)
            continue
        if m and not m.get("ambiguous"):
            want.setdefault(cid, set()).add(m["parent_id"])
        else:
            partial.add(cid)
    for a in con.execute("SELECT service, parent_id FROM actions WHERE status IN ('pending','in_progress','replaced',"
                         "'needs_attention') AND imported IS NULL AND service IS NOT NULL AND parent_id IS NOT NULL"):
        want.setdefault(a["service"], set()).add(a["parent_id"])
    con.commit()
    changed = 0
    servers: dict = {}                       # the same server added twice: one set of wanted items, sent once
    for cid, arr in ctx.arrs.items():
        if hasattr(arr, "set_tag"):
            servers.setdefault(str(getattr(arr, "url", cid)).rstrip("/").lower(), []).append(cid)
    # one server added under two addresses can't be told apart: no connection removes the tag from an item that
    # any connection of the same kind wants (with two real servers, at worst a tag stays until the next scan)
    by_kind: dict = {}
    for cid, arr in ctx.arrs.items():
        by_kind.setdefault(getattr(arr, "kind", None), set()).update(want.get(cid, set()))
    for cids in servers.values():
        if down & set(cids):
            continue
        arr = ctx.arrs[cids[0]]
        keep_others = bool(partial & set(cids))
        if keep_others:
            log.info("%s: a broken file isn't known there, so %s is only added this time, not removed", arr.name,
                     BROKEN_TAG)
        try:
            changed += arr.set_tag(BROKEN_TAG, set().union(*(want.get(c, set()) for c in cids)),
                                   remove_others=not keep_others, keep=by_kind.get(getattr(arr, "kind", None), set()))
        except ApiError as e:
            log.info("%s: couldn't update its %s tag (%s)", arr.name, BROKEN_TAG, e)
    if changed:
        log.info("%d item(s) tagged or untagged %s in Sonarr/Radarr", changed, BROKEN_TAG)
    return changed


def arr_page(ctx, path: str | None = None, service: str | None = None,
             parent_id: int | None = None) -> tuple[str, str] | str:
    """(Sonarr/Radarr's name, the address of the item's page) for a library file, or for a replacement's item
    (service and parent_id); otherwise why not, in a few words."""
    if service is None:
        service, holders = settings_mod.owner_lookup(ctx.settings)(path) if path else (None, [])
        if service is None:
            return "it isn't in any of your library folders"
        if not service:
            return "this file's folder is listed more than once under Connections" if \
                settings_mod.in_doubled(ctx.settings, holders) else "this file's folder isn't connected to Sonarr/Radarr"
    arr = ctx.arrs.get(service)
    if not arr or not hasattr(arr, "web_page"):
        return "its Sonarr/Radarr connection can't be used (see Connections)"
    try:
        if parent_id is None:
            if hasattr(arr, "_epfiles"):       # (the window keeps its connections: read today's lists, not old ones)
                arr._series = arr._movies = None
                arr._epfiles = {}
            m = arr.match(path)
            if not m:
                return f"{arr.name} doesn't list this file"
            if m.get("ambiguous"):
                return f"{arr.name} lists this file for more than one item"
            parent_id = m["parent_id"]
        url = arr.web_page(parent_id)
    except ApiError:
        return f"{arr.name} couldn't be asked"
    return (arr.name, url) if url else f"{arr.name} didn't give a page for it"


def _health_gate(ctx, arr) -> str | None:
    """Why this Sonarr/Radarr can't fetch a new copy now, from its own health checks (health_gate), or None.
    Its checks not being readable isn't a reason: the steps that follow find out about a connection that's down."""
    if not (ctx.cfg.get("arr") or {}).get("health_gate", True) or not hasattr(arr, "health_problem"):
        return None
    try:
        return arr.health_problem()
    except ApiError as e:
        if not getattr(arr, "_health_logged", False):
            arr._health_logged = True
            log.info("%s: %s", arr.name, e)
        return None


def _health_file() -> str:
    return os.path.join(paths.sub("state"), "arr_health.json")


def _save_json(path: str, data) -> None:
    """Write a small state file whole (never half): a reader holding it open (the window) is waited for briefly."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    for i in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 9:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(0.05)


def _save_health_waits(waiting: dict) -> None:
    """Which connections made replacements wait in the latest Auto-replace run, for the Dashboard."""
    try:
        _save_json(_health_file(), waiting)
    except OSError as e:
        log.info("couldn't save the replacements' wait: %s", e)


def health_waits() -> list[dict]:
    """[{name, why, count, at}] from the latest Auto-replace run (the Dashboard's notice)."""
    try:
        with open(_health_file(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return []
    out = []
    for v in d.values() if isinstance(d, dict) else []:
        if isinstance(v, dict) and isinstance(v.get("name"), str) and v.get("why") in Arr.HEALTH_GATES.values() \
                and isinstance(v.get("count"), int) and isinstance(v.get("at"), (int, float)):
            out.append(v)
    return out


def _import_time(imported) -> float | None:
    if not isinstance(imported, str):
        return None
    try:
        t = dt.datetime.fromisoformat(re.sub(r"(\.\d+)", "", imported).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        ts = t.timestamp()
    except (ValueError, OverflowError, TypeError):
        return None
    return ts if 0 < ts < now() + 86400 else None


def _not_as_imported(f, grab: dict) -> str | None:
    """Why a first try doesn't blocklist this download: nothing shows the file is still exactly what it brought.
    Blocklisting needs positive evidence (a known import time, the file not modified after it, no silent change
    FrameMedic found, the size it recorded where it recorded one); a repeat blocklists anyway. None: go ahead."""
    t = _import_time(grab.get("_imported"))
    if t is None:
        return "when Sonarr/Radarr imported it isn't known, so its download isn't blocklisted on a first try"
    size = grab.get("_imported_size")
    if not isinstance(size, int):      # (its time alone proves little: Sonarr/Radarr can reset a file's date)
        return ("Sonarr/Radarr didn't record the size it imported, so its download isn't blocklisted on a first "
                "try")
    if not f["mtime"]:
        return "when the file last changed isn't known, so its download isn't blocklisted on a first try"
    if float(f["mtime"]) > t + 120:
        return ("it changed after Sonarr/Radarr imported it (another program may have rewritten it), so its "
                "download isn't blocklisted on a first try")
    keys = f.keys() if hasattr(f, "keys") else f
    detail = f["hash_detail"] if "hash_detail" in keys else None
    status = f["hash_status"] if "hash_status" in keys else None
    if detail and "bitrot" in str(detail).lower() and status in ("suspect", "corrupt"):
        return ("it changed on disk after it was imported (silent corruption), so its download isn't blocklisted "
                "on a first try")
    if size != int(f["size"] or 0):
        return ("it isn't the size Sonarr/Radarr imported, so its download isn't blocklisted on a first try")
    return None


def _note_unmonitored(con, ctx, aid: int, item_key, m) -> None:
    """Remember which of the item's episodes (or the movie) weren't monitored, so they're unmonitored again
    once replaced (restore_monitoring). A repeat attempt carries the first attempt's list: by then FrameMedic has
    monitored them itself."""
    if not (ctx.cfg.get("arr") or {}).get("restore_monitoring", True):
        return
    prev = con.execute("SELECT id, restore_unmonitored FROM actions WHERE item_key=? AND id<? AND imported IS NULL "
                       "AND restore_unmonitored IS NOT NULL ORDER BY id DESC LIMIT 1", (item_key, aid)).fetchone()
    try:
        ids = json.loads(prev["restore_unmonitored"]) if prev else list(m.get("unmonitored_ids") or [])
    except ValueError:
        ids = []
    ids = [i for i in ids if isinstance(i, int) and not isinstance(i, bool) and i in m["item_ids"]]
    if prev:
        con.execute("UPDATE actions SET restore_unmonitored=NULL WHERE id=?", (prev["id"],))   # (now this one's)
    if ids:
        con.execute("UPDATE actions SET restore_unmonitored=? WHERE id=?", (json.dumps(ids), aid))
    con.commit()


def restore_monitoring(con, ctx) -> int:
    """Unmonitor again the episodes/movies FrameMedic monitored to search, once their replacement is done: it
    passed its check, or you restored the original. Kept for the next pass when Sonarr/Radarr can't be reached.
    Returns how many were put back."""
    done = 0
    if not (ctx.cfg.get("arr") or {}).get("restore_monitoring", True):
        con.execute("UPDATE actions SET restore_unmonitored=NULL WHERE restore_unmonitored IS NOT NULL")
        con.commit()                     # (you turned it off: nothing noted before is put back either)
        return 0
    for a in con.execute("SELECT id, service, restore_unmonitored FROM actions WHERE restore_unmonitored IS NOT NULL "
                         "AND imported IS NULL AND status IN ('verified','purged','restored')").fetchall():
        con.commit()                     # never hold the database while asking Sonarr/Radarr
        arr = ctx.arrs.get(a["service"]) if a["service"] else None
        if not arr or not hasattr(arr, "set_monitored"):
            continue
        try:
            ids = [i for i in json.loads(a["restore_unmonitored"]) if isinstance(i, int) and not isinstance(i, bool)]
        except ValueError:
            ids = []
        if ids:
            try:
                arr.set_monitored(ids, False)
            except ApiError as e:
                log.info("action %d: couldn't unmonitor its items again yet: %s", a["id"], e)
                continue
            log.info("action %d: unmonitored %d item(s) again, as they were before the replacement", a["id"], len(ids))
            done += 1
        con.execute("UPDATE actions SET restore_unmonitored=NULL WHERE id=?", (a["id"],))
        con.commit()
    return done


def _kept_group(m) -> str | None:
    """A match's release group, kept only if it shares nothing with any key saved in FrameMedic."""
    g = m.get("release_group") if m else None
    return g if g and not shares_saved_key(g) else None


def _record(con, f, m, conn_id, reason, qpath, status, strike, note, item_key=None, stage=None) -> int:
    cur = con.execute(
        """INSERT INTO actions(pkey,path,service,item_key,parent_id,item_ids,file_id,label,reason,quarantine_path,
           status,strike,created,updated,note,stage,release_group) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (f["pkey"], f["path"], conn_id, item_key, m and m["parent_id"], json.dumps(m["item_ids"]) if m else None,
         m and m["file_id"], m and m["label"], reason, qpath, status, strike, now(), now(), note, stage,
         _kept_group(m)))
    con.commit()
    return cur.lastrowid


def quarantine_list(con) -> list[dict]:
    out, away = [], set()
    for a in con.execute("SELECT * FROM actions WHERE quarantine_path IS NOT NULL "
                         "AND status NOT IN ('purged','restored','rolled_back','in_progress') ORDER BY id DESC").fetchall():
        try:
            size = os.path.getsize(a["quarantine_path"]) if _there(a["quarantine_path"], away) else 0
        except OSError:
            size = 0
        out.append({**dict(a), "size": size})
    return out


QUARANTINE_OPEN = ('purged', 'restored', 'rolled_back', 'in_progress')
STILL_FOLLOWED = ('pending', 'replaced')      # its replacement is on its way, or waiting for its check


def withdraw_deletion(con, ids, restore: bool = False) -> None:
    """An earlier Ready to delete for these, and the yes that came with it, doesn't count any more: you're asked anew.
    restore: you want them back, so they aren't deleted automatically either, even if that can't be done right now."""
    con.executemany("UPDATE actions SET delete_requested=NULL, delete_risk_ok=NULL" + (", restore_asked=?" if restore else "")
                    + " WHERE id=?", [(now(), int(i)) if restore else (int(i),) for i in ids])
    con.commit()


def request_deletion(con, ctx: Context, ids: list[int], risky_ok: list[int] | None = None,
                     seen: dict | None = None) -> dict:
    """You marked quarantined files "Ready to delete". They're deleted right away, or, if a run is going,
    as soon as it lets go (every run starts and ends by deleting what you marked). You decided, so this
    happens in any mode, also with the safety brake on. "unseen": those that can't be found right now. They aren't
    marked: nothing is deleted some day because a drive comes back."""
    ids = [int(i) for i in ids]
    withdraw_deletion(con, ids)
    rows = con.execute(f"SELECT id, quarantine_path FROM actions WHERE id IN ({','.join('?' * len(ids))}) AND "
                       f"quarantine_path IS NOT NULL AND status NOT IN {QUARANTINE_OPEN}", ids).fetchall()
    unseen = quarantine_unseen(rows)
    # exactly the file you saw when you clicked, and consent only for what you ticked
    marks = {a["id"]: seen.get(a["id"]) if seen is not None else quick_id(a["quarantine_path"])
             for a in rows if a["id"] not in unseen}
    risky = {int(i) for i in risky_ok or []}
    con.executemany(f"UPDATE actions SET delete_requested=?, delete_risk_ok=?, delete_qid=? WHERE id=? AND status NOT IN "
                    f"{QUARANTINE_OPEN}",
                    [(now(), 1 if i in risky else None, qid, i) for i, qid in marks.items()])
    con.commit()
    out = {"deleted": 0, "waiting": 0, "failed": [], "kept": [], "unseen": sorted(unseen)}
    if not marks:
        return out
    try:
        lock = RunLock(wait=2)
        lock.__enter__()
    except SetupError:
        return {**out, "waiting": len(marks)}
    try:
        out = delete_requested(con, ctx, only=set(marks))
        return {**out, "unseen": sorted(unseen.union(out["unseen"]))}
    finally:
        lock.__exit__(None, None, None)


def drop_unseen(con, ids) -> list[int]:
    """Take entries off the quarantine list whose file can't be found: you removed it, its drive died, it's from another
    PC... Nothing is deleted: a file that still exists stays where it is. One whose replacement is still on its way or
    waiting for its check stays on the list, so that's followed to the end. Returns the ids taken off."""
    try:
        lock = RunLock(wait=3)
        lock.__enter__()
    except SetupError:
        raise ValueError("A scan is going. Try again once it has finished (or stop it).") from None
    try:
        ids = [int(i) for i in ids]
        rows = con.execute(f"SELECT * FROM actions WHERE id IN ({','.join('?' * len(ids))}) AND quarantine_path IS NOT "
                           f"NULL AND status NOT IN {(*QUARANTINE_OPEN, *STILL_FOLLOWED)} ORDER BY id", ids).fetchall()
        unseen = quarantine_unseen(rows)
        rows = [a for a in rows if a["id"] in unseen]
        for a in rows:
            # (an item that never got its new copy stays monitored in Sonarr/Radarr)
            con.execute("UPDATE actions SET status='purged', delete_requested=NULL, delete_risk_ok=NULL, "
                        "restore_unmonitored=CASE WHEN new_path IS NOT NULL THEN restore_unmonitored END, "
                        "note=COALESCE(note,'')||?, updated=? WHERE id=?",
                        (f"; taken off the list by you. Its file couldn't be found, so it wasn't deleted: "
                         f"{a['quarantine_path']}", now(), a["id"]))
            log.info("action %d: taken off the quarantine list by you; its file couldn't be found and wasn't deleted: %s",
                     a["id"], a["quarantine_path"])
        con.commit()
        return [a["id"] for a in rows]
    finally:
        lock.__exit__(None, None, None)


def delete_requested(con, ctx: Context, only: set[int] | None = None) -> dict:
    """Delete the quarantined files you marked "Ready to delete" (only: just these). Call with the run lock held."""
    out = {"deleted": 0, "waiting": 0, "failed": [], "kept": [], "unseen": []}
    away: set = set()

    def ask_again(a, why: str, where: str = "kept") -> None:
        con.execute("UPDATE actions SET delete_requested=NULL, delete_risk_ok=NULL, note=COALESCE(note,'')||?, updated=? "
                    "WHERE id=? AND delete_requested IS ?",
                    (f"; not deleted: {why}", now(), a["id"], a["delete_requested"]))
        out[where].append(a["id"])

    unseen = "it couldn't be found when its turn came (a drive offline?). Press Ready to delete again"
    for a in con.execute("SELECT * FROM actions WHERE delete_requested IS NOT NULL AND quarantine_path IS NOT NULL "
                         f"AND status NOT IN {QUARANTINE_OPEN}").fetchall():
        if only is not None and a["id"] not in only:
            continue
        con.commit()                          # never hold the database while a drive or Sonarr/Radarr is asked
        q = a["quarantine_path"]
        if not _there(q, away):
            ask_again(a, unseen, "unseen")
            continue
        confirmed: dict = {}
        risk = deletion_risk(con, a, ctx, confirmed)
        if risk and not a["delete_risk_ok"]:  # it became risky since you asked: ask again
            ask_again(a, f"{risk} (press Ready to delete again if you're sure)")
            continue
        # the very replacement Sonarr/Radarr just confirmed (never another one looked up afresh); if it can't be
        # found, held and checked again right now, the original stays unless you accepted that risk
        good = con.execute("SELECT * FROM actions WHERE id=?", (confirmed["good"],)).fetchone() \
            if not risk and confirmed.get("good") else None
        if not risk and good is None:
            good = {"id": None, "new_path": None}
        held = _hold_unchanged(good["new_path"]) if good is not None and good["new_path"] else None
        try:
            if good is not None:
                # Sonarr/Radarr confirmed above; now the replacement itself, held from here to the deletion
                exact = _bound_path(held, good["new_path"]) if held else None
                fine, why = _replacement_still_fine(con, good, read=exact) if good["id"] else (False, "not found")
                if not fine or (os.name == "nt" and not (held and exact and _same_file(held, good["new_path"]))):
                    risk = f"its replacement couldn't be confirmed at the moment of deleting ({why or 'not held'})"
                    if not a["delete_risk_ok"]:
                        ask_again(a, f"{risk} (press Ready to delete again if you're sure)")
                        continue
            if not _quarantine_unchanged(con, a, clicked=True):
                if os.path.exists(q):
                    ask_again(a, "the file in quarantine changed after you asked")
                else:                         # (since a moment ago)
                    ask_again(a, unseen, "unseen")
                continue
            con.commit()
            # still your word? From here to the next commit it can't be withdrawn
            if not con.execute("UPDATE actions SET delete_requested=delete_requested WHERE id=? AND delete_requested IS ? "
                               "AND delete_risk_ok IS ?", (a["id"], a["delete_requested"], a["delete_risk_ok"])).rowcount:
                continue
            os.remove(q)                      # (an error when it isn't there any more: then it isn't called deleted)
            log_deletion(q, f"you marked it Ready to delete; it was quarantined from {a['path']}"
                            + (f" ({risk}; you confirmed)" if risk else ""))
            _remove_sidecar(q, a)
            con.execute("UPDATE actions SET status='purged', note=COALESCE(note,'')||?, updated=? WHERE id=?",
                        ("; deleted by you from quarantine", now(), a["id"]))
            out["deleted"] += 1
        except OSError as e:
            out["failed"].append((a["id"], f"#{a['id']}: {e.strerror or e}"))
            log.warning("couldn't delete %s: %s", q, e)
        finally:
            _release(held)
    con.commit()
    if out["deleted"]:
        prune_quarantine_dirs(ctx.cfg)
    return out


def _counting_replacement(con, a):
    """The replacement whose check lets this original go: its own (verified), or a later verified one for the
    same item (superseded); None when there's no such replacement."""
    if a["status"] == "verified":
        return con.execute("SELECT * FROM actions WHERE id=?", (a["id"],)).fetchone()   # as it is now
    if a["status"] == "superseded":
        return next((g for g in con.execute(
            "SELECT * FROM actions WHERE item_key=? AND id>? AND status='verified' "
            "AND verified_at IS NOT NULL AND imported IS NULL", (a["item_key"], a["id"])).fetchall()
            if _fine_or_rebound(con, g)[0]), None)
    return None


def release_of_action(ctx: Context, a: dict) -> dict | str:
    """Where a replacement's new copy came from, for "Report broken download": a read-only lookup in
    Sonarr/Radarr's history. Changes nothing, blocklists nothing. `a` is the action row (read by the caller,
    so this can run off the window's thread)."""
    if not a.get("new_path"):
        return "This replacement has no downloaded copy to report."
    arr = ctx.arrs.get(a.get("service")) if a.get("service") else None
    if not arr or not hasattr(arr, "release_of"):
        return "Sonarr/Radarr isn't connected for this item, so FrameMedic can't look up the download."
    try:
        ids = json.loads(a.get("item_ids") or "[]")
    except ValueError:
        ids = []
    try:
        r = arr.release_of(a["new_path"], a.get("parent_id"), ids)
    except Exception as e:
        return f"Couldn't ask {arr.name}: {e}"
    if isinstance(r, dict):
        log.info("action %s: looked up where the new copy came from (for reporting)", a.get("id"))
    return r


def restore_action(con, ctx: Context, action_id: int) -> str:
    """Move a quarantined file back and ask Sonarr/Radarr to rescan. Returns a message. Never while a run
    is going (it could be deleting that same file)."""
    a = con.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
    if not a or not a["quarantine_path"]:
        raise ValueError(f"No quarantined file for #{action_id}.")
    withdraw_deletion(con, [action_id], restore=True)
    try:
        lock = RunLock(wait=3)
        lock.__enter__()
    except SetupError:
        raise ValueError("A run is in progress. Restore it once the run has finished (or stop the run).") from None
    try:
        a = con.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()     # as it is now
        if a["status"] == "purged":
            raise ValueError(f"#{action_id} was deleted meanwhile.")
        if a["imported"] or a["stage"] == "imported":
            raise ValueError(f"#{action_id} was imported from another database, so FrameMedic can't be sure the "
                             f"file at {a['quarantine_path']} is that item. Move it back by hand if you want it.")
        q, orig = a["quarantine_path"], a["path"]
        if not os.path.exists(q):
            raise ValueError(f"The quarantined file can't be found right now. Is its drive or share offline? {q}")
        if _library_away(con, ctx.cfg, a, empty=False):
            raise ValueError("The library folder it came from isn't there (is its drive offline?), so the file stays in "
                             f"quarantine. Restore it once the folder is back, or move it by hand: {q}")
        if not os.path.isfile(q) or _is_link(q) or not a["quarantine_qid"] or quick_id(q) != a["quarantine_qid"]:
            raise ValueError(f"The file at {q} isn't the one FrameMedic put in quarantine (or it can't tell), so it "
                             "wasn't moved. Move it back by hand if it's the one you want.")
        dest = orig
        # a delete whose outcome was never settled, or an item imported from another database
        unsettled = a["stage"] in ("deleting", "imported") or bool(a["imported"])
        if os.path.exists(dest) or unsettled:     # never where an unfinished delete could still reach it
            base, ext = os.path.splitext(orig)
            dest, n = f"{base}.restored{ext}", 2
            while os.path.exists(dest):
                dest, n = f"{base}.restored-{n}{ext}", n + 1
        try:
            safe_move(q, dest, expect_qid=a["quarantine_qid"])
        except SourceNotRemoved as e:
            if not e.identical:
                raise ValueError(str(e)) from None
            log.warning("restored %s, but couldn't remove its copy in quarantine", dest)
        _remove_sidecar(q, a)
        con.execute("UPDATE actions SET status='restored', delete_requested=NULL, updated=?, "
                    "note=COALESCE(note,'')||'; restored by user' WHERE id=?", (now(), a["id"]))
        # an earlier "Replace on next run" for this file is withdrawn (its row can still be there when the delete
        # was never confirmed; a renamed file's row carries its mark along). Not one for another file now there
        if dest == orig or not os.path.exists(orig):
            _forget_replace_mark(con, a)
        con.commit()
        log.info("RESTORED %s -> %s", q, dest)
    finally:
        lock.__exit__(None, None, None)
    # (in the background: a restore is clicked in the window, which a slow server mustn't hold up)
    threading.Thread(target=refresh_media, args=(ctx, dest), daemon=True, name="media-refresh").start()
    msg = f"Restored to {dest}. It's left alone unless you mark it Replace on next run."
    arr = ctx.arrs.get(a["service"])
    if arr and a["parent_id"]:
        try:
            arr.rescan(a["parent_id"])
            msg += f" {arr.name} was asked to rescan it."
        except ApiError as e:
            msg += f" Couldn't ask {arr.name} to rescan ({e}); refresh it there by hand."
        msg += f" If a replacement is still downloading and you don't want it, remove it from the {arr.name} queue."
    prune_quarantine_dirs(ctx.cfg)
    return msg


# ---------------------------------------------------------------------------- a whole run

class RunLock:
    """Only one run at a time; the OS releases it if the process dies."""

    held_here = 0               # how many this process holds right now (see lock_held_here)
    _count_lock = threading.Lock()

    def __init__(self, wait: float = 0.0, yield_short: bool = False):
        self.f = open(os.path.join(paths.sub("state"), "run.lock"), "a+")
        self.wait = wait        # a real run retries briefly: the window may be checking the lock right then
        self.yield_short = yield_short      # a scan: a short run of new downloads gives way to it
        self._held = False

    def __enter__(self):
        import msvcrt
        until = time.time() + self.wait
        while True:
            try:
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                with RunLock._count_lock:
                    RunLock.held_here += 1
                self._held = True
                return self
            except OSError:
                if self.yield_short and _short_run_going():
                    # the nightly scan is never lost to a short run of new downloads: it stops now, we wait
                    self.yield_short = False
                    log.info("a short run of new downloads is going: asking it to stop for this scan")
                    request_stop(now_too=True)
                    until, self._yield_until = time.time() + 120, time.time() + 1800
                if getattr(self, "_yield_until", 0) and time.time() >= until and time.time() < self._yield_until \
                        and _short_run_going(fresh=120):
                    until = time.time() + 30            # (still finishing a Sonarr/Radarr call: keep waiting)
                if time.time() >= until:
                    self.f.close()
                    raise SetupError("Another scan is already running.") from None
                time.sleep(0.2)

    def __exit__(self, *a):
        import msvcrt
        try:
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        self.f.close()
        if self._held:
            self._held = False
            with RunLock._count_lock:
                RunLock.held_here -= 1


def _short_run_going(fresh: float | None = None) -> bool:
    """The run holding the lock is a short run of new downloads (from its live progress file, whose process is
    still there: one left by a short run that crashed says nothing about the run holding the lock now). fresh:
    and its file changed within that many seconds."""
    d = live_mod.read() or {}
    ok = d.get("kind") == "new" and d.get("state") == "running" and proc.pid_alive(d.get("pid"))
    if ok and fresh is not None:
        ok = isinstance(d.get("updated"), (int, float)) and now() - d["updated"] < fresh
    return ok


def request_stop(now_too: bool = False) -> bool:
    """Ask the run going on in another FrameMedic process (e.g. the nightly task) to stop: after the checks in
    progress, or with now_too, abandoning those too (their files are checked next time). False if the request
    couldn't be written."""
    try:
        with open(paths.stop_request_file(), "w", encoding="utf-8") as f:
            f.write(("now " if now_too else "") + str(now()))
        return True
    except OSError:
        return False


def stop_requested() -> bool:
    return os.path.exists(paths.stop_request_file())


def stop_now_requested() -> bool:
    """A stop request that also abandons the checks in progress."""
    try:
        with open(paths.stop_request_file(), encoding="utf-8") as f:
            return f.read(16).startswith("now")
    except (OSError, ValueError):       # (not readable as text: a plain stop)
        return False


def clear_stop_request(older_than: float | None = None) -> None:
    """Remove the stop request; with older_than, only one made before that time (so a request sent just
    as a run starts still stops it)."""
    p = paths.stop_request_file()
    try:
        if older_than is not None and os.path.getmtime(p) >= older_than:
            return
        os.remove(p)
    except OSError:
        pass


def lock_held_here() -> bool:
    """Does this process hold the run lock (its own run, or a restore, Ready to delete or an install)?"""
    return RunLock.held_here > 0


def run_active() -> bool:
    """Is a run going on right now (in this app or the scheduled task)?"""
    try:
        with RunLock():
            return False
    except SetupError:
        return True


def remaining_work(con) -> dict:
    return {"unchecked": con.execute("SELECT COUNT(*) FROM files WHERE probe_status IS NULL").fetchone()[0],
            "deep_left": con.execute("SELECT COUNT(*) FROM files WHERE probe_status IN ('ok','suspect') "
                                     "AND deep_status IS NULL").fetchone()[0]}


RUN_KINDS = {"full": None, "quick": {"probe"}, "deep": {"deep"}, "checksums": {"hash", "verify"},
             "newfiles": None}           # (every kind of check, but only for new and changed files)


def run(ctx: Context, report_only: bool = False, minutes: float | None = None,
        sample: int | None = None, respect_hours: bool = True, quick_only: bool = False,
        only: str | None = None) -> dict:
    """One run. With respect_hours (the scheduled task), work stops at the end of FrameMedic active
    hours and continues at the next window; outside active hours it does nothing."""
    ctx.validate()
    mode = "report" if report_only else ctx.cfg["mode"]
    sched = ctx.cfg["schedule"]
    proc.ABORT.clear()
    if proc.setup_running():
        raise SetupError("FrameMedic is being installed or updated: try again once that's done (the scheduled scan "
                         "starts as usual).")
    outside = respect_hours and not minutes and not active_hours.in_window(
        dt.datetime.now(), sched["start_at"], sched.get("end_at"))
    if outside and _short_run_going():          # (a scan outside its hours does nothing: no need to stop that one)
        log.info("outside FrameMedic active hours; a short run of new downloads is going, so nothing else to do")
        return {"status": "outside_hours", "minutes": 0, "resume_at": None}
    with RunLock(wait=5, yield_short=not outside):
        clear_stop_request(older_than=now())    # one from before this run held the lock is stale; a later one stops it
        con = store.connect()
        try:
            mark_interrupted_runs(con)
            rec = RunRecord(con, mode)
            stats: dict = {"mode": mode, "probed": 0, "deep_checked": 0, "new_corrupt": [], "new_suspect": [],
                           "outcomes": []}
            nowdt = dt.datetime.now()
            if respect_hours and not minutes and not active_hours.in_window(nowdt, sched["start_at"], sched.get("end_at")):
                nxt = active_hours.next_start(nowdt, sched["start_at"])
                log.info("outside FrameMedic active hours; nothing to do until %s", nxt.strftime("%Y-%m-%d %H:%M"))
                stats.update(minutes=0, status="outside_hours", resume_at=nxt.timestamp())
                rec.finish(stats, "outside_hours", "outside FrameMedic active hours", nxt.timestamp())
                return stats
            log.info("=== run started (mode=%s%s) ===", mode, "" if respect_hours else ", ignoring active hours")
            budget = Budget(ctx, minutes, respect_hours)
            kinds = RUN_KINDS.get("quick" if quick_only else (only or "full"))
            live = live_mod.Live(run_id=rec.id, by=getattr(ctx, "started_by", "") or "command",
                                 kind="sample" if sample is not None else ("quick" if quick_only else (only or "full")),
                                 sample=sample, mode=mode, until=budget.deadline,
                                 until_kind=budget.kind if budget.deadline is not None else None,
                                 stages=live_mod.plan(kinds, mode, ctx.cfg.get("fingerprint", {}).get("enabled", True),
                                                      scoped=only == "newfiles"),
                                 stats=stats, started=rec.t0)
            ctx.live = live
            outer_progress = ctx.progress

            def progress(phase, done, total, current=""):
                try:
                    live.progress(phase, done, total, current)
                except Exception:
                    pass
                outer_progress(phase, done, total, current)
            ctx.progress = progress
            newfiles = only == "newfiles"
            # Each task before the checks only when this kind of run needs it. New files only: no media-server
            # flags, re-check requests (but new copies that replacements wait on are checked) or earlier findings
            # (those wait for a scan of the whole library), and a
            # drive check only before replacing if the last one is over a day old (replacements always pause for
            # a disk the last check found failing).
            new_since = now() - 86400 * ctx.cfg["checks"]["new_file_days"] if newfiles else None
            checks_quick = kinds is None or "probe" in kinds
            if ctx.cfg["smart"].get("enabled") and (not newfiles or (mode == "replace" and _drives_checked_ago(con)
                                                                     > 86400)):
                ctx.progress("drives", 0, 0, "Checking drive health")
                try:
                    disks, saved = smart.check_and_record(con, ctx.tools.get("smartctl", ""), stop=lambda: (
                        ctx.cancel.is_set() or ctx.stop_now.is_set() or stop_requested()))
                    ctx.fresh_disks = disks                     # (used by the brake even if saving failed)
                except Exception as e:
                    log.warning("drive health check failed: %s", e)
            if mode == "replace":
                recover_interrupted_replacements(con, ctx)
            stats["deleted_by_you"] = delete_requested(con, ctx)["deleted"]      # what you marked, any mode
            ctx.health_run, ctx.health_waiting, ctx.health_keys = True, {}, {}   # (this scan's, across passes)
            stats.update(sync_inventory(con, ctx))
            keys = None
            if sample is not None:
                allk = [r[0] for r in con.execute("SELECT pkey FROM files")]
                keys = random.sample(allk, min(sample, len(allk)))
            if not newfiles and (kinds is None or kinds & {"probe", "deep"}):     # (flagged files go first)
                stats["plex_flagged"] = sync_plex(con, ctx, budget)
            if checks_quick:                     # (the runtime check compares a quick check's length)
                try:
                    sync_runtimes(con, ctx, since=new_since)
                    apply_runtime_checks(con, ctx)
                except Exception as e:
                    log.warning("runtime check skipped: %s", e)
            if keys is not None:
                flagged = [r[0] for r in con.execute("SELECT pkey FROM files WHERE plex_flag IS NOT NULL")]
                keys = list(dict.fromkeys(flagged + keys))
            limit = ctx.cfg["replace"]["max_per_run"]
            outcomes: list[dict] = []
            live.outcomes = outcomes            # (added to in place below)
            # Replace what earlier runs found first, so a window that's full of checks can't starve them.
            if mode == "replace":
                check_unbraked_runs(con, ctx, rec.id)  # before any replacement: findings no brake has seen
            n = 0
            if checks_quick and not newfiles:    # before any replacement: a re-check wins. (A scan without quick checks,
                n = _start_rechecks(con, keys)   # or of a sample without these files, would only drop their results)
            if n:
                log.info("%d file(s) you asked to check again go first", n)
            if mode != "replace" and not budget.expired():
                # Report only: still notice arrivals and checked copies; deleting waits for Auto-replace
                stats.update(follow_up_actions(con, ctx, purge=False, deletions_considered=False))
                if kinds is None and not quick_only and sample is None:
                    start_followed_rechecks(con, ctx)
            if mode == "replace" and not budget.expired():
                ctx.progress("replace", 0, 0, "Following up earlier replacements")
                stats.update(follow_up_actions(con, ctx))
                if kinds is None and not quick_only and sample is None:       # (before any replacement: a re-check wins)
                    start_followed_rechecks(con, ctx)
                try:
                    ctx.progress("replace", 0, 0, "Replacing corrupt files found earlier")
                    outcomes += plan_replacements(con, ctx, True, limit, budget, new_since, before_checks=True)
                except ApiError as e:
                    outcomes.append({"outcome": "braked", "note": f"Sonarr/Radarr error: {e}"})
            rec.save(stats, force=True)
            if quick_only:
                only = "quick"
            run_checks(con, ctx, budget, keys, rec, stats, kinds=RUN_KINDS.get(only or "full"),
                       new_only=(only == "newfiles"))
            live.stage(live.d["stages"][-1])
            live.step("Replacements" if mode == "replace" else "Wrapping up")
            store.finish_rechecks(con)
            if only and only != "full":
                stats["only"] = only
            if quick_only:
                stats["quick_only"] = True
            try:
                stats["runtime_flagged"] = apply_runtime_checks(con, ctx)
            except Exception as e:
                log.warning("runtime check skipped: %s", e)
            if mode == "replace":
                stats["brake_set"] = apply_brake(ctx, len(stats["new_corrupt"]))
                stats["brake_checked"] = True           # saved with the run: not counted again later, ...
                rec.save(stats, force=True)             # ... also when the scan is cut short after this
            used = sum(1 for o in outcomes if o.get("attempted"))
            if mode == "replace" and not budget.expired():
                # what this run's checks found about new copies is recorded before anything else moves
                follow_up_actions(con, ctx, purge=False)
            if not budget.expired():
                try:
                    ctx.progress("replace", 0, 0, "Planning replacements")
                    outcomes += plan_replacements(con, ctx, mode == "replace", max(0, limit - used), budget,
                                                  new_since)
                except ApiError as e:
                    outcomes.append({"outcome": "braked", "note": f"Sonarr/Radarr error: {e}"})
            stats["outcomes"] = outcomes
            stats["deleted_by_you"] = stats.get("deleted_by_you", 0) + delete_requested(con, ctx)["deleted"]
            if not budget.expired():
                try:
                    stats["tagged"] = sync_broken_tags(con, ctx, budget)
                except Exception as e:                 # (a tag is never worth a failed scan)
                    log.info("tags not updated: %s", e)
            stats["minutes"] = round((now() - rec.t0) / 60, 1)
            stats.update(remaining_work(con))
            if budget.reason == "hours" or (budget.reason == "time" and minutes):
                status = "paused"
                reason = "end of FrameMedic active hours" if budget.reason == "hours" else "time limit"
                resume = active_hours.next_start(dt.datetime.now(), sched["start_at"]).timestamp() \
                    if budget.reason == "hours" else None
            elif budget.reason == "user":
                status, reason, resume = "stopped", "stopped by user", None
            else:
                status, reason, resume = "completed", "", None
            stats["status"], stats["resume_at"] = status, resume
            rec.finish(stats, status, reason, resume)
            from . import reports
            stats["report"] = reports.write_latest(con, ctx)
            notify_run(con, ctx, stats, rec.t0)
            if status != "stopped":                      # (never after a stop: the next run may be waiting)
                note_tdarr_flows(con, ctx, stats["new_corrupt"])
            log.info("=== run %s after %.1f min: quick %d, deep %d, new corrupt %d, new suspect %d%s%s ===",
                     status, stats["minutes"], stats["probed"], stats["deep_checked"], len(stats["new_corrupt"]),
                     len(stats["new_suspect"]), (f"; {stats['abandoned']} unfinished check(s) left for next time"
                                                if stats.get("abandoned") else ""),
                     (f"; {stats['tdarr_busy']} file(s) Tdarr is working on left for later"
                      if stats.get("tdarr_busy") else ""))
            live.finish(status)
            ctx.progress("done", 1, 1, "Finished")
            return stats
        finally:
            live = getattr(ctx, "live", None)
            if live is not None:
                if not live.finished:
                    live.finish("ended")
                ctx.live = None
                ctx.progress = outer_progress
            proc.ABORT.clear()
            clear_stop_request()
            con.close()


def _start_rechecks(con, sample: list[str] | None) -> int:
    if sample is None:
        return store.start_queued_rechecks(con)
    return sum(store.start_queued_rechecks(con, f"pkey IN ({','.join('?' * len(part))})", part)
               for part in (sample[i:i + 500] for i in range(0, len(sample), 500)))


# ---- new downloads checked soon after Sonarr/Radarr import them (arr.new_imports_minutes, while the app is open)
def _imports_file() -> str:
    return os.path.join(paths.sub("state"), "new_imports.json")


def _load_imports() -> dict:
    try:
        with open(_imports_file(), encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    since = d.get("since") if isinstance(d.get("since"), dict) else {}
    pend = d.get("pending") if isinstance(d.get("pending"), dict) else {}
    done = d.get("done") if isinstance(d.get("done"), dict) else {}
    looked = d.get("looked") if isinstance(d.get("looked"), dict) else {}
    return {"since": {k: v for k, v in since.items() if isinstance(v, str)},
            "looked": {k: v for k, v in looked.items() if isinstance(v, (int, float))},
            "pending": {k: v for k, v in pend.items() if isinstance(v, (int, float))},
            # handed over for checking: path -> [its modified time then, when] (a record at the boundary of the
            # next look comes back: the same file isn't checked twice)
            "done": {k: v for k, v in done.items() if isinstance(v, list) and len(v) == 2
                     and all(isinstance(x, (int, float)) for x in v)},
            # the files Tdarr had open at the last look: one it has let go of is checked once it has settled
            "tdarr": [p for p in (d.get("tdarr") if isinstance(d.get("tdarr"), list) else [])
                      if isinstance(p, str)][:1000]}


def _save_imports(d: dict) -> None:
    try:
        _save_json(_imports_file(), d)
    except OSError as e:
        log.info("couldn't save the new downloads to check: %s", e)


NEW_IMPORTS_PER_RUN = 25           # a short run checks at most this many (the rest wait for the next one)
_HISTORY_ERRORS: dict[str, str] = {}


def _just_after(iso: str | None) -> str | None:
    """One second after a history record's time, in UTC (the next look starts after it, so it isn't read again).
    Never later than a day from now (a server clock that slipped can't stop the looks), never an odd value."""
    if not iso:
        return None
    try:
        t = dt.datetime.fromisoformat(re.sub(r"(\.\d+)", "", iso).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=dt.timezone.utc)
        t = t.astimezone(dt.timezone.utc) + dt.timedelta(seconds=1)
    except (ValueError, OverflowError):
        return None
    t = min(t, dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1))
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def poll_new_imports(ctx) -> list[str]:
    """Ask each Sonarr/Radarr what it imported since the last time (the first time only notes the time, so its
    past history is never replayed), and return the new files that are ready to check: still there, in a library
    folder, not quarantine, and older than Skip files changed in the last (minutes). Others wait (two days)."""
    st = _load_imports()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for cid, arr in ctx.arrs.items():
        if not hasattr(arr, "imports_since"):
            continue
        since = st["since"].get(cid)
        looked = st["looked"].get(cid)
        if not since or not looked or now() - looked > 2 * 86400:
            st["since"][cid] = stamp       # a first look (or FrameMedic wasn't open for days): only the time is noted
            st["looked"][cid] = now()
            continue
        try:
            found, last = arr.imports_since(since)
        except ApiError as e:
            if _HISTORY_ERRORS.get(cid) != str(e):         # logged when it changes, not every look
                log.info("%s: %s", arr.name, e)
            _HISTORY_ERRORS[cid] = str(e)
            continue
        _HISTORY_ERRORS.pop(cid, None)
        st["looked"][cid] = now()
        st["since"][cid] = _just_after(last) or since
        exts = {e.lower() for e in ctx.cfg["checks"]["extensions"]}
        skips = [s.lower() for s in ctx.cfg["checks"]["skip_name_contains"]]
        for p in found[:500]:              # (a server can't fill the list without end)
            name = os.path.basename(p).lower()
            if _under_a_library(ctx.cfg, p) and os.path.splitext(name)[1] in exts \
                    and not any(s in name for s in skips):      # (anything else is never kept, let alone opened)
                st["pending"].setdefault(p, now())
    # files Tdarr was working on and has let go of: checked like a new download, once they've settled
    if getattr(ctx, "tdarr", None) is not None:
        busy = tdarr_busy(ctx)
        if not ctx.__dict__.get("_tdarr_busy", {}).get("err"):    # (a Tdarr that didn't answer lets nothing "go")
            for p in st["tdarr"]:
                if key_of(p) not in busy and _under_a_library(ctx.cfg, p) and os.path.exists(p):
                    st["pending"].setdefault(p, now())
            st["tdarr"] = sorted(busy.values())
    st["done"] = {p: v for p, v in st["done"].items() if now() - v[1] < 2 * 86400}
    ready, keep = [], {}
    age = 60 * ctx.cfg["checks"].get("min_file_age_minutes", 60)
    for p, seen in st["pending"].items():
        if not _under_a_library(ctx.cfg, p):          # before anything opens it
            continue
        try:
            mtime = os.stat(p).st_mtime
        except OSError:
            continue                               # gone (or renamed by Sonarr/Radarr): nothing to check
        if settings_mod.owner_of(ctx.settings, p) is None or settings_mod.in_quarantine(ctx.settings, p):
            continue
        if p in st["done"] and abs(st["done"][p][0] - mtime) <= 1:
            continue                               # already handed over, unchanged since
        if now() - (seen if mtime > now() + DAY else mtime) >= age and len(ready) < NEW_IMPORTS_PER_RUN:
            ready.append(p)
            st["done"][p] = [mtime, now()]
        elif now() - seen < 2 * 86400:
            keep[p] = seen
    st["pending"] = keep                           # (the ready ones are checked now; a scan picks up any missed)
    _save_imports(st)
    return ready


def sync_paths(con, ctx, paths_: list[str]) -> list[str]:
    """Add or refresh just these files in the inventory, by the same rules as a full listing (a video file in a
    library folder, the innermost one, never in quarantine). Returns their keys."""
    cfg = ctx.cfg
    exts = {e.lower() for e in cfg["checks"]["extensions"]}
    skips = [s.lower() for s in cfg["checks"]["skip_name_contains"]]
    roots = sorted(cfg["general"]["roots"], key=lambda r: len(key_of(r)), reverse=True)
    keys, ts = [], now()
    # new downloads are handed over once they've settled (poll_new_imports waits for that): found changed just
    # before the settle time, so they count as new and are checked at once
    found = ts - 60 * float(cfg["checks"].get("min_file_age_minutes") or 0) - 1
    for p in paths_:
        name = os.path.basename(p).lower() if isinstance(p, str) else ""
        if not _under_a_library(cfg, p) or os.path.splitext(name)[1] not in exts or any(s in name for s in skips) \
                or settings_mod.in_quarantine(ctx.settings, p):
            continue
        k = key_of(p)
        root = next((r for r in roots if k.startswith(key_of(r).rstrip("\\/") + os.sep)), None)
        try:
            st = os.stat(p)
        except OSError:
            continue
        if root is None or not os.path.isfile(p) or _is_link(p):
            continue
        old = con.execute("SELECT size, mtime FROM files WHERE pkey=?", (k,)).fetchone()
        if old is None:
            con.execute("INSERT INTO files(pkey,path,root,size,mtime,first_seen,last_seen,changed_at) "
                        "VALUES(?,?,?,?,?,?,?,?)", (k, p, root, st.st_size, st.st_mtime, ts, ts, found))
        elif old["size"] != st.st_size or abs((old["mtime"] or 0) - st.st_mtime) > 1:
            con.execute("""UPDATE files SET path=?, root=?, size=?, mtime=?, last_seen=?, probe_at=NULL,
                           probe_status=NULL, probe_detail=NULL, duration=NULL, info=NULL, deep_at=NULL,
                           deep_status=NULL, deep_detail=NULL, deep_errors=NULL, plex_flag=NULL,
                           user_override=NULL, verdict=NULL, hash=NULL, hash_at=NULL, hash_status=NULL,
                           hash_detail=NULL, hash_error=NULL, hash_error_at=NULL, hash_again=NULL,
                           deep_bad=NULL, fresh_left=NULL, verdict_before=NULL, meta_status=NULL, meta_detail=NULL,
                           tdarr_note=NULL, changed_at=?
                           WHERE pkey=?""",
                        (p, root, st.st_size, st.st_mtime, ts, found, k))
        keys.append(k)
    con.commit()
    return keys


def run_new_imports(ctx: Context, paths_: list[str]) -> dict:
    """A short run that checks just these new downloads: quick and deep checks, with the follow-up of earlier
    replacements before (so a replacement's arrival is noted first) and after (so its check counts). Nothing is
    replaced or deleted here; the next scan does that."""
    ctx.validate()
    proc.ABORT.clear()
    if proc.setup_running():
        raise SetupError("FrameMedic is being installed or updated: try again once that's done.")
    with RunLock(wait=5):
        clear_stop_request(older_than=now())
        con = store.connect()
        outer_progress, live = ctx.progress, None
        try:
            mark_interrupted_runs(con)
            mode = ctx.cfg["mode"]
            rec = RunRecord(con, mode, kind="new")        # (still seen by the brake: check_unbraked_runs)
            stats: dict = {"mode": mode, "probed": 0, "deep_checked": 0, "new_corrupt": [], "new_suspect": [],
                           "outcomes": [], "kind": "new downloads"}
            log.info("=== checking %d new download(s) ===", len(paths_))
            budget = Budget(ctx, None, False)
            kinds = RUN_KINDS["full"]
            live = live_mod.Live(run_id=rec.id, by=getattr(ctx, "started_by", "") or "command", kind="new",
                                 sample=None, mode=mode, until=None, until_kind=None,
                                 stages=live_mod.plan(kinds, "report", ctx.cfg.get("fingerprint", {}).get("enabled", True),
                                                      scoped=True),
                                 stats=stats, started=rec.t0)
            ctx.live = live

            def progress(phase, done, total, current=""):
                try:
                    live.progress(phase, done, total, current)
                except Exception:
                    pass
                outer_progress(phase, done, total, current)
            ctx.progress = progress
            keys = sync_paths(con, ctx, paths_)
            stats.update(files=len(keys), new=len(keys))
            follow_up_actions(con, ctx, purge=False, should_stop=budget.expired)   # an arrival first
            if keys and not budget.expired():
                run_checks(con, ctx, budget, keys, rec, stats, kinds=kinds, by_stage=True)
            if not budget.expired():                          # (asked to stop, e.g. for the nightly scan: at once)
                follow_up_actions(con, ctx, purge=False, should_stop=budget.expired)   # and its check
            stats["deleted_by_you"] = delete_requested(con, ctx)["deleted"]      # (Ready to delete, asked meanwhile)
            status = "stopped" if budget.reason == "user" else "completed"
            stats["minutes"] = round((now() - rec.t0) / 60, 1)
            stats["status"], stats["resume_at"] = status, None
            rec.finish(stats, status, "stopped" if status == "stopped" else "", None)
            if status == "completed":
                note_tdarr_flows(con, ctx, stats["new_corrupt"])
            log.info("=== new downloads %s: quick %d, deep %d, new corrupt %d%s ===", status, stats["probed"],
                     stats["deep_checked"], len(stats["new_corrupt"]),
                     f"; {stats['tdarr_busy']} file(s) Tdarr is working on left for later"
                     if stats.get("tdarr_busy") else "")
            live.finish(status)
            ctx.progress("done", 1, 1, "Finished")
            return stats
        finally:
            if live is not None and not live.finished:
                live.finish("ended")
            ctx.live = None
            ctx.progress = outer_progress
            proc.ABORT.clear()
            clear_stop_request()
            con.close()


def quarantine_junk(cfg, path: str, expect: tuple | None = None) -> str:
    """Move a junk file into the quarantine folder (same drive), with a note of where it came from. Only a plain
    file (not a folder or a link), and only the file that was listed: expect=(size, mtime) as it was shown."""
    if not os.path.isfile(path) or _is_link(path):
        raise OSError("it isn't a plain file any more, so it wasn't moved")
    if not expect or expect[0] is None:
        raise OSError("couldn't confirm it's the file that was listed, so it wasn't moved")
    if expect:
        st = os.stat(path)
        if st.st_size != expect[0] or abs(st.st_mtime - (expect[1] or 0)) > 1e-3:
            raise OSError("it changed since it was listed, so it wasn't moved")
    stamp = dt.date.today().isoformat()
    q = unique_path(quarantine_path_for(cfg, path, os.path.join("junk", stamp)))
    mark_quarantine_dir(cfg, q)
    try:
        safe_move(path, q, expect=tuple(expect))      # through a hold, against the file as it was listed
    except SourceNotRemoved as e:
        if e.identical:
            try:
                os.remove(q)
            except OSError:
                pass
        raise OSError(str(e)) from None
    try:
        with open(q + ".json", "x", encoding="utf-8") as fh:      # a new note: never replaces one that's there
            json.dump({"original_path": path, "moved": dt.datetime.now().isoformat(timespec="seconds"),
                       "reason": "junk or leftover file in a library folder"}, fh, indent=2)
    except FileExistsError:
        log.warning("a note already exists next to %s; left as it is", q)
    return q


def check_one(ctx: Context, path: str, dense: bool = False) -> dict:
    """Check a single file (not stored). For the 'Check a file' tool."""
    if not ctx.tools["ffprobe"] or not ctx.tools["ffmpeg"]:
        raise SetupError("ffmpeg and ffprobe weren't found; set where they are in Settings > App > Tools.",
                         "settings:tools")
    p = checks.probe(ctx.cfg, path)
    out = {"probe": p}
    if p["status"] in ("ok", "suspect"):
        out["deep"] = checks.deep_check(ctx.cfg, path, p["duration"], p["info"], dense)
    for r in out.values():                       # (this check is made once)
        r["detail"] = (r.get("detail") or "").replace(checks.TRY_AGAIN, "")
    return out


def tool_problems(tools: dict, drive_checks: bool = True) -> list[dict]:
    """Tools that weren't found, for the dashboard: FFmpeg is required (level "err"); smartctl only matters while
    drive checks are on, and without it Windows' own basic disk health is still read (level "warn")."""
    out = []
    if not tools.get("ffmpeg") or not tools.get("ffprobe"):
        missing = [n for n in ("ffmpeg", "ffprobe") if not tools.get(n)]
        out.append({"tool": "FFmpeg", "missing": missing, "level": "err",
                    "why": "FrameMedic needs ffmpeg and ffprobe to read and check video files.",
                    "links": [("ffmpeg.org/download", "https://ffmpeg.org/download.html"),
                              ("Windows builds (gyan.dev)", "https://www.gyan.dev/ffmpeg/builds/")],
                    "hint": "or run: winget install Gyan.FFmpeg"})
    if drive_checks and not tools.get("smartctl"):
        out.append({"tool": "smartmontools", "missing": ["smartctl"], "level": "warn",
                    "why": "Without smartctl, drive checks only get Windows' basic disk health, not the full SMART "
                           "readings.",
                    "links": [("smartmontools.org", "https://www.smartmontools.org/wiki/Download")],
                    "hint": "or run: winget install smartmontools.smartmontools"})
    return out


def data_home_note() -> str:
    return f"{APP_ID} data folder: {paths.home()}"

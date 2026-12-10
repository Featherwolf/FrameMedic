"""The scan engine: inventory, checks, replacements, follow-ups. Used by both the GUI and the CLI."""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import logging
import logging.handlers
import os
import random
import re
import threading
import time

from . import APP_ID, active_hours, checks, credstore, paths, proc, settings as settings_mod, smart, store
from .clients import ApiError, Arr, Plex
from .util import fmt_ts, key_of, now

log = logging.getLogger("framemedic")


def setup_logging(console: bool = False, level=logging.INFO) -> None:
    if getattr(log, "_configured", False):
        return
    log.setLevel(level)
    fh = logging.handlers.TimedRotatingFileHandler(os.path.join(paths.log_dir(), "framemedic.log"),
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
    """Something the user has to fix in Settings before a scan can run."""


class Context:
    """Everything a run needs. Build with Context.create(settings)."""

    def __init__(self, s: dict):
        self.settings = s
        self.tools = proc.find_tools(s["tools"])
        self.cfg = settings_mod.engine_config(s, self.tools)
        self.arrs: dict[str, Arr] = {}
        for c in s["connections"]:
            if not c.get("enabled", True):
                continue
            key = credstore.connection_key(c["id"])
            if key:
                self.arrs[c["id"]] = Arr(c["kind"], c["url"], key, settings_mod.path_maps(c), c["name"], c["id"])
        self.plex = None
        if s["plex"].get("enabled"):
            tok = credstore.plex_token()
            if tok:
                self.plex = Plex(s["plex"]["url"], tok)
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
            raise SetupError("ffmpeg and ffprobe were not found. Install FFmpeg (for example "
                             "'winget install Gyan.FFmpeg') or set their location in Settings > Tools.")
        if not self.cfg["general"]["roots"]:
            raise SetupError("No library folders yet. Add a Sonarr or Radarr connection in Connections "
                             "and tick the library folders to scan.")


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


def walk_roots(cfg: dict, junk: list | None = None):
    """Yield (root, path, size, mtime) for every video file; append junk files to `junk`."""
    exts = {e.lower() for e in cfg["checks"]["extensions"]}
    skips = [s.lower() for s in cfg["checks"]["skip_name_contains"]]
    for root in cfg["general"]["roots"]:
        stack = [root]
        while stack:
            d = stack.pop()
            try:
                with os.scandir(d) as it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                stack.append(e.path)
                            elif os.path.splitext(e.name)[1].lower() in exts and \
                                    not any(s in e.name.lower() for s in skips):
                                st = e.stat()
                                yield root, e.path, st.st_size, st.st_mtime
                            elif junk is not None:
                                kind = junk_kind(e.name, cfg)
                                if kind:
                                    st = e.stat()
                                    junk.append((root, e.path, kind, st.st_size, st.st_mtime))
                        except OSError:
                            continue
            except OSError as ex:
                log.warning("cannot read folder %s: %s", d, ex)


def sync_inventory(con, ctx: Context) -> dict:
    cfg = ctx.cfg
    t0 = now()
    for root in cfg["general"]["roots"]:
        if not os.path.isdir(root):
            raise SetupError(f"Library folder {root} is not reachable. Is the drive online?")
        with os.scandir(root) as it:
            empty = not any(True for _ in it)
        if empty:
            raise SetupError(f"Library folder {root} is empty; refusing to continue.")
    ctx.progress("inventory", 0, 0, "Listing library files")
    known = {r["pkey"]: (r["size"], r["mtime"]) for r in con.execute("SELECT pkey,size,mtime FROM files")}
    seen, new, changed = set(), 0, 0
    ts = now()
    junk: list = []
    for root, path, size, mtime in walk_roots(cfg, junk):
        k = key_of(path)
        seen.add(k)
        old = known.get(k)
        if old is None:
            con.execute("INSERT INTO files(pkey,path,root,size,mtime,first_seen,last_seen) VALUES(?,?,?,?,?,?,?)",
                        (k, path, root, size, mtime, ts, ts))
            new += 1
        elif old[0] != size or abs((old[1] or 0) - mtime) > 1:
            con.execute("""UPDATE files SET path=?, root=?, size=?, mtime=?, last_seen=?, probe_at=NULL,
                           probe_status=NULL, probe_detail=NULL, duration=NULL, info=NULL, deep_at=NULL,
                           deep_status=NULL, deep_detail=NULL, deep_errors=NULL, plex_flag=NULL,
                           user_override=NULL, verdict=NULL, hash=NULL, hash_at=NULL, hash_status=NULL,
                           hash_detail=NULL, meta_status=NULL, meta_detail=NULL WHERE pkey=?""",
                        (path, root, size, mtime, ts, k))
            changed += 1
        if len(seen) % 2000 == 0:
            ctx.progress("inventory", len(seen), 0, f"Listing library files ({len(seen):,})")
    gone = [k for k in known if k not in seen]
    if known and len(gone) > max(500, 0.2 * len(known)):
        log.warning("%d known files are missing (%.0f%%) - not forgetting them this run", len(gone),
                    100 * len(gone) / len(known))
        gone = []
    for k in gone:
        con.execute("DELETE FROM files WHERE pkey=?", (k,))
    first = {r[0]: r[1] for r in con.execute("SELECT pkey, first_seen FROM junk")}
    con.execute("DELETE FROM junk")
    con.executemany("INSERT OR REPLACE INTO junk(pkey,path,root,kind,size,mtime,first_seen) VALUES(?,?,?,?,?,?,?)",
                    [(key_of(p), p, r, kind, sz, mt, first.get(key_of(p), ts)) for r, p, kind, sz, mt in junk])
    con.commit()
    stats = {"files": len(seen), "new": new, "changed": changed, "gone": len(gone), "junk": len(junk),
             "walk_seconds": round(now() - t0)}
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


def sync_runtimes(con, ctx: Context) -> int:
    """Store the runtime Sonarr/Radarr expect for each file (series runtime / movie runtime)."""
    if not ctx.cfg.get("runtime", {}).get("enabled", True):
        return 0
    expected: dict[str, float] = {}
    by_series_dir: dict[str, float] = {}
    for arr in ctx.arrs.values():
        try:
            if arr.kind == "sonarr":
                for s in arr.series():
                    if s.get("runtime"):
                        by_series_dir[key_of(arr.to_local(s["path"]))] = float(s["runtime"])
            else:
                for m in arr.movies():
                    mf = m.get("movieFile") or {}
                    p = mf.get("path") or (os.path.join(m["path"], mf["relativePath"]) if mf.get("relativePath") else "")
                    if p and m.get("runtime"):
                        expected[key_of(arr.to_local(p))] = float(m["runtime"])
        except ApiError as e:
            log.warning("runtime check: couldn't read %s: %s", arr.name, e)
    n = 0
    rows = con.execute("SELECT pkey, path, root FROM files").fetchall()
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


def sync_plex(con, ctx: Context) -> int:
    if not ctx.plex or not ctx.settings["plex"].get("flag_unanalysed", True):
        return 0
    ctx.progress("plex", 0, 0, "Asking Plex for items it couldn't analyse")
    try:
        problems = ctx.plex.media_problems(list(ctx.cfg["general"]["roots"]))
    except Exception as e:
        log.warning("Plex check skipped: %s", e)
        return 0
    before = {r[0] for r in con.execute("SELECT pkey FROM files WHERE plex_flag IS NOT NULL")}
    con.execute("UPDATE files SET plex_flag=NULL WHERE plex_flag IS NOT NULL")
    n = 0
    for k, why in problems.items():
        n += con.execute("UPDATE files SET plex_flag=? WHERE pkey=?", (why, k)).rowcount
    for k in before | set(problems):
        store.refresh_verdict(con, k)
    con.commit()
    log.info("Plex: %d library files have no duration/codec info in Plex", n)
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
        self.plex = ctx.plex if s.get("pause_while_plex_transcoding") else None
        self._last_plex = 0.0

    def expired(self) -> bool:
        if not self.ctx.cancel.is_set() and stop_requested():
            log.info("stop requested from the FrameMedic window or tray")
            self.ctx.cancel.set()
        if self.ctx.cancel.is_set():
            self.reason = self.reason or "user"
            return True
        if self.deadline is not None and now() >= self.deadline:
            self.reason = self.reason or self.kind
            return True
        return False

    def wait_if_plex_busy(self) -> bool:
        """False if time ran out (or Stop) while waiting for Plex to finish transcoding."""
        if not self.plex:
            return not self.expired()
        announced = False
        while not self.expired():
            if now() - self._last_plex < 60 and not announced:
                return True
            self._last_plex = now()
            try:
                busy = self.plex.transcoding()
            except Exception:
                return True
            if not busy:
                if announced:
                    log.info("Plex idle again, resuming")
                return True
            if not announced:
                log.info("Plex is transcoding (%d); pausing deep checks", busy)
                self.ctx.progress("paused", 0, 0, "Paused while Plex is transcoding")
                announced = True
            for _ in range(60):
                if self.expired():
                    return False
                time.sleep(1)
        return False


def _recheck_clause(cfg) -> str:
    r = cfg.get("recheck", {})
    parts = []
    if r.get("ok_days"):
        parts.append(f"(deep_at < {now() - 86400 * r['ok_days']} AND probe_status IN ('ok','suspect'))")
    if r.get("suspect_days"):
        parts.append(f"(verdict='suspect' AND deep_at < {now() - 86400 * r['suspect_days']} "
                     f"AND probe_status IN ('ok','suspect'))")
    return (" OR " + " OR ".join(parts)) if parts else ""


class RunRecord:
    """This run's row in the runs table, kept up to date so a crash still leaves a trace."""

    def __init__(self, con, mode: str):
        self.con = con
        self.t0 = now()
        self.id = con.execute("INSERT INTO runs(started,ended,mode,stats,status,updated) VALUES(?,?,?,?,?,?)",
                              (self.t0, None, mode, "{}", "running", self.t0)).lastrowid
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


def mark_interrupted_runs(con) -> int:
    """Runs still marked 'running' while we hold the run lock were cut short (crash, reboot, killed)."""
    n = con.execute("UPDATE runs SET status='interrupted', ended=COALESCE(updated, started), "
                    "reason='the app was closed, crashed or the PC restarted' WHERE status='running'").rowcount
    con.commit()
    if n:
        log.warning("%d earlier run(s) were interrupted; carrying on where they left off", n)
    return n


SEASON_DIR = re.compile(r"^(season|series|specials|s\d{1,2}\b|staffel|saison|temporada)", re.I)
RISK_WEIGHTS = {"requested": 1000, "plex": 100, "probe_suspect": 60, "runtime": 50, "corrupt_neighbour": 40,
                "low_bitrate": 35, "probe_warnings": 30, "corrupt_in_show": 20}
RISK_TEXT = {"requested": "you asked for it to be checked again", "plex": "Plex couldn't analyse it", "probe_suspect": "the quick check found something odd",
             "runtime": "shorter than its expected runtime", "corrupt_neighbour": "another file in its folder is corrupt",
             "low_bitrate": "much lower bitrate than the rest of its folder",
             "probe_warnings": "ffprobe printed warnings", "corrupt_in_show": "the same show has corrupt files"}


def risk_scores(con, pkeys: list[str] | None = None) -> dict[str, tuple[int, list[str]]]:
    """{pkey: (score, reasons)} from what the quick checks already know. Higher = more likely broken,
    so it is deep-checked sooner. Files with no warning signs score 0."""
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
        out[k] = (sum(RISK_WEIGHTS[x] for x in reasons), reasons)
    return out


def risk_order(con, pkeys: list[str], mtimes: dict[str, float] | None = None) -> list[str]:
    """Most likely broken first; ties (including everything without warning signs) newest first."""
    scores = risk_scores(con, pkeys)
    if mtimes is None:
        mtimes = {r[0]: r[1] or 0 for r in con.execute("SELECT pkey, mtime FROM files")}
    return sorted(pkeys, key=lambda k: (-scores.get(k, (0, []))[0], -mtimes.get(k, 0)))


def run_checks(con, ctx: Context, budget: Budget, sample: list[str] | None = None,
               record: RunRecord | None = None, stats: dict | None = None, quick_only: bool = False,
               kinds: set | None = None) -> dict:
    """Quick + deep checks in priority order until done or the budget expires.

    When the budget expires no new checks start; in-flight ones get `grace_minutes` to finish, then
    they're abandoned (their files stay unchecked and are picked up first next time). A file is only
    ever recorded when its check completed."""
    cfg = ctx.cfg
    c = cfg["checks"]
    stats = stats if stats is not None else {}
    stats.update({"probed": 0, "deep_checked": 0, "new_corrupt": [], "new_suspect": [], "stopped_early": False,
                  "abandoned": 0, "fingerprinted": 0, "verified": 0, "bitrot": 0,
                  # seconds spent per kind of check (one worker's time), for average scan time
                  "time": {"probe": 0.0, "deep": 0.0, "hash": 0.0, "verify": 0.0},
                  "bytes_hashed": 0})
    newcut = now() - 86400 * c["new_file_days"]
    agecut = now() - 60 * c["min_file_age_minutes"]
    recheck = _recheck_clause(cfg)
    s_where, s_params = "", []
    if sample is not None:
        s_where = f" AND pkey IN ({','.join('?' * len(sample))})" if sample else " AND 0"
        s_params = list(sample)

    def q(sql, extra=()):
        return [r[0] for r in con.execute(sql + s_where + " ORDER BY (plex_flag IS NULL), mtime DESC",
                                          (*extra, *s_params))]

    def deep_queue(new_only: bool) -> list[str]:
        sql = f"SELECT pkey FROM files WHERE ((probe_status IN ('ok','suspect') AND deep_status IS NULL){recheck})"
        params: list = []
        if new_only:
            sql += " AND (mtime>=? OR plex_flag IS NOT NULL OR queued='rechecking')"
            params.append(newcut)
        keys = [r[0] for r in con.execute(sql + s_where + " ORDER BY (plex_flag IS NULL), mtime DESC",
                                          (*params, *s_params))]
        return risk_order(con, keys)

    fp = cfg.get("fingerprint", {})
    fp_on = fp.get("enabled", True)
    verify_cut = now() - 86400 * float(fp.get("verify_days") or 0)

    def hash_queue(new_only: bool) -> list[str]:
        if not fp_on:
            return []
        extra = (" AND mtime>=?", (newcut,)) if new_only else ("", ())
        return q("SELECT pkey FROM files WHERE verdict='ok' AND hash IS NULL AND hash_status IS NULL" + extra[0],
                 extra[1])

    def verify_queue() -> list[str]:
        if not fp_on or not fp.get("verify_days"):
            return []
        return [r[0] for r in con.execute("SELECT pkey FROM files WHERE hash IS NOT NULL AND hash_status='ok' "
                                          "AND hash_at < ?" + s_where + " ORDER BY hash_at", (verify_cut, *s_params))]

    phases = [
        ("probe", lambda: q("SELECT pkey FROM files WHERE probe_status IS NULL AND (queued='rechecking' OR "
                            "(mtime<? AND (mtime>=? OR plex_flag IS NOT NULL)))", (agecut, newcut)), True),
        ("deep", lambda: deep_queue(True), True),
        ("hash", lambda: hash_queue(True), True),
        ("probe", lambda: q("SELECT pkey FROM files WHERE probe_status IS NULL AND mtime<? AND mtime<? "
                            "AND plex_flag IS NULL", (agecut, newcut)), False),
        ("deep", lambda: deep_queue(False), False),
        ("verify", verify_queue, False),
        ("hash", lambda: hash_queue(False), False),
    ]
    if quick_only:
        kinds = {"probe"}
    if kinds:
        phases = [p for p in phases if p[0] in kinds]
    workers = max(1, int(cfg["schedule"]["workers"]))
    grace = 60 * float(cfg["schedule"].get("grace_minutes", 3))
    pool = cf.ThreadPoolExecutor(max_workers=workers)
    try:
        for task, get_keys, new_only in phases:
            keys = get_keys()
            if not keys:
                continue
            label = {"probe": "Quick check", "deep": "Deep check", "hash": "Checksums",
                     "verify": "Verifying checksums"}[task] + (" (new files)" if new_only else "")
            log.info("phase: %s %s files: %d", task, "new/flagged" if new_only else "backlog", len(keys))
            it = iter(keys)
            running: dict = {}
            started_at: dict = {}
            done_count = 0
            exhausted = False
            stop_since = None
            ctx.progress(label, 0, len(keys), "")
            while True:
                while not exhausted and len(running) < workers:
                    if budget.expired() or (task == "deep" and not budget.wait_if_plex_busy()):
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
                    if task == "probe":
                        fut = pool.submit(checks.probe, cfg, r["path"])
                    elif task in ("hash", "verify"):
                        fut = pool.submit(checks.fingerprint, r["path"])
                    else:
                        fut = pool.submit(checks.deep_check, cfg, r["path"], r["duration"] or 0,
                                          json.loads(r["info"] or "{}"), (r["mtime"] or 0) >= newcut)
                    running[fut] = r
                    started_at[fut] = time.monotonic()
                if not running:
                    break
                # also notice the deadline while every worker is busy (no free slot to try)
                if not stats["stopped_early"] and budget.expired():
                    stats["stopped_early"] = True
                    exhausted = True
                if stats["stopped_early"]:
                    stop_since = stop_since or now()
                    if not proc.ABORT.is_set() and (now() - stop_since >= grace or ctx.stop_now.is_set()):
                        log.info("abandoning %d check(s) still in progress; those files stay unchecked", len(running))
                        proc.ABORT.set()
                    ctx.progress("stopping", 0, 0, f"Finishing {len(running)} check(s) in progress")
                finished, _ = cf.wait(running, timeout=2, return_when=cf.FIRST_COMPLETED)
                for fut in finished:
                    r = running.pop(fut)
                    elapsed = time.monotonic() - started_at.pop(fut, time.monotonic())
                    k = r["pkey"]
                    try:
                        res = fut.result()
                    except proc.Aborted:
                        stats["abandoned"] += 1         # not recorded: stays unchecked
                        continue
                    except Exception as e:
                        res = {"status": "error", "detail": f"check failed: {e}"}
                    stats["time"][task] += elapsed
                    if task in ("hash", "verify") and "hash" in res:
                        stats["bytes_hashed"] += res.get("size", 0)
                        res = _apply_fingerprint(con, r, res, fp)
                        stats["fingerprinted" if task == "hash" else "verified"] += 1
                        stats["bitrot"] += res.get("bitrot", 0)
                    elif task in ("hash", "verify"):
                        pass     # read error: try again next run
                    elif task == "probe":
                        con.execute("UPDATE files SET probe_at=?, probe_status=?, probe_detail=?, duration=?, info=? "
                                    "WHERE pkey=?", (now(), res["status"], res["detail"], res.get("duration"),
                                                     json.dumps(res.get("info") or {}), k))
                        stats["probed"] += 1
                    else:
                        con.execute("UPDATE files SET deep_at=?, deep_status=?, deep_detail=?, deep_errors=? WHERE pkey=?",
                                    (now(), res["status"], res["detail"], res.get("errors"), k))
                        stats["deep_checked"] += 1
                    before = r["verdict"]
                    v = store.refresh_verdict(con, k)
                    if v != before and v in ("corrupt", "suspect"):
                        stats["new_" + v].append(r["path"])
                        log.warning("%s [%s] %s: %s", v.upper(), task, r["path"], res.get("detail", ""))
                    done_count += 1
                    if done_count % 20 == 0:
                        con.commit()
                    if record:
                        record.save(stats)
                    if not stats["stopped_early"]:
                        ctx.progress(label, done_count, len(keys), os.path.basename(r["path"]))
                    if done_count % (500 if task in ("probe", "hash", "verify") else 100) == 0:
                        log.info("  %s: %d/%d done", task, done_count, len(keys))
            con.commit()
            if stats["stopped_early"]:
                log.info({"user": "stopped by user", "hours": "end of FrameMedic active hours reached",
                          "time": "time limit reached"}.get(budget.reason, "stopping") + "; progress saved")
                break
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
        con.commit()
    return stats


def _apply_fingerprint(con, r, res: dict, fp: dict) -> dict:
    """Record a checksum result: a new baseline, a successful re-verification, or a mismatch."""
    k = r["pkey"]
    if res["zero_mib"] >= 2:
        detail = f"{res['zero_mib']} MiB of the file are zero bytes (unwritten data: an incomplete download or copy)"
        con.execute("UPDATE files SET hash_status='corrupt', hash_detail=?, hash_at=? WHERE pkey=?", (detail, now(), k))
        return {"status": "corrupt", "detail": detail}
    if r["hash"] is None:
        st = "suspect" if res["zero_mib"] == 1 else "ok"
        detail = "1 MiB of the file is zero bytes" if st == "suspect" else None
        con.execute("UPDATE files SET hash=?, hash_at=?, hash_status=?, hash_detail=? WHERE pkey=?",
                    (res["hash"], now(), st, detail, k))
        return {"status": st, "detail": detail or ""}
    if res["size"] != r["size"]:
        return {"status": "ok", "detail": ""}       # modified: the next inventory resets it
    if res["hash"] == r["hash"]:
        con.execute("UPDATE files SET hash_at=? WHERE pkey=?", (now(), k))
        return {"status": "ok", "detail": ""}
    level = "corrupt" if fp.get("changed_verdict") == "corrupt" else "suspect"
    when = f" (last verified {fmt_ts(r['hash_at'])})" if r["hash_at"] else ""
    detail = (f"checksum changed{when} although the file wasn't modified: silent corruption (bitrot)")
    con.execute("UPDATE files SET hash_status=?, hash_detail=? WHERE pkey=?", (level, detail, k))
    log.error("BITROT %s: %s", r["path"], detail)
    return {"status": level, "detail": detail, "bitrot": 1}


# ---------------------------------------------------------------------------- replacement

def quarantine_path_for(cfg, path: str, stamp: str) -> str:
    drive, rest = os.path.splitdrive(path)
    base = drive + os.sep if drive else os.path.dirname(path)
    return os.path.join(base, cfg["replace"]["quarantine_dirname"], stamp, rest.lstrip("\\/"))


def recover_interrupted_replacements(con, ctx: Context) -> int:
    """Replacements cut short by a crash or reboot: roll back if Sonarr/Radarr hadn't deleted the
    file yet, otherwise finish them (re-monitor + search)."""
    n = 0
    for a in con.execute("SELECT * FROM actions WHERE status='in_progress'").fetchall():
        n += 1
        stage, q, orig = a["stage"] or "start", a["quarantine_path"], a["path"]
        if stage in ("start", "quarantining", "quarantined"):
            note = "interrupted before Sonarr/Radarr deleted it"
            if q and os.path.exists(q) and not os.path.exists(orig):
                os.makedirs(os.path.dirname(orig), exist_ok=True)
                os.rename(q, orig)
                note += "; file put back"
            con.execute("UPDATE actions SET status='rolled_back', note=?, updated=? WHERE id=?", (note, now(), a["id"]))
            log.warning("replacement #%d was interrupted (%s) - rolled back", a["id"], stage)
        else:  # deleted: the Arr record is gone, so finish the job
            arr = ctx.arrs.get(a["service"])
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
                            (f"interrupted after the delete and the search couldn't be started: {e}", now(), a["id"]))
    con.commit()
    return n


def follow_up_actions(con, ctx: Context) -> dict:
    """Earlier replacements: arrived? timed out? verified? purge old quarantine."""
    rc = ctx.cfg["replace"]
    out = {"replaced": 0, "timed_out": 0, "purged": 0}
    for a in con.execute("SELECT * FROM actions WHERE status='pending'").fetchall():
        arr = ctx.arrs.get(a["service"])
        if not arr:
            continue
        try:
            p = arr.current_file(a["parent_id"], json.loads(a["item_ids"]))
        except ApiError as e:
            log.warning("action %d: cannot ask %s: %s", a["id"], arr.name, e)
            continue
        if p:
            con.execute("UPDATE actions SET status='replaced', new_path=?, updated=? WHERE id=?", (p, now(), a["id"]))
            out["replaced"] += 1
            log.info("action %d: replacement arrived: %s", a["id"], p)
        elif now() - a["created"] > 3600 * rc["replacement_timeout_hours"]:
            con.execute("UPDATE actions SET status='needs_attention', note=?, updated=? WHERE id=?",
                        (f"no replacement downloaded within {rc['replacement_timeout_hours']}h", now(), a["id"]))
            out["timed_out"] += 1
    for a in con.execute("SELECT * FROM actions WHERE status='replaced'").fetchall():
        f = con.execute("SELECT verdict FROM files WHERE pkey=?", (key_of(a["new_path"] or ""),)).fetchone()
        if f and f["verdict"] == "ok":
            con.execute("UPDATE actions SET status='verified', updated=? WHERE id=?", (now(), a["id"]))
        elif f and f["verdict"] == "corrupt":
            con.execute("UPDATE actions SET status='superseded', note=COALESCE(note,'')||'; replacement was bad too', "
                        "updated=? WHERE id=?", (now(), a["id"]))
    for a in con.execute("SELECT * FROM actions WHERE status='needs_attention' AND quarantine_path IS NULL").fetchall():
        f = con.execute("SELECT verdict FROM files WHERE pkey=?", (a["pkey"],)).fetchone()
        if not f or f["verdict"] in ("ok", "ignored"):
            con.execute("UPDATE actions SET status='resolved', updated=? WHERE id=?", (now(), a["id"]))
    cutoff = now() - 86400 * rc["quarantine_days"]
    for a in con.execute("SELECT * FROM actions WHERE status IN ('verified','superseded') "
                         "AND quarantine_path IS NOT NULL AND created < ?", (cutoff,)).fetchall():
        if a["status"] == "superseded" and not con.execute(
                "SELECT 1 FROM actions WHERE item_key=? AND status='verified'", (a["item_key"],)).fetchone():
            continue
        q = a["quarantine_path"]
        try:
            for f in (q, q + ".json"):
                if os.path.exists(f):
                    os.remove(f)
            con.execute("UPDATE actions SET status='purged', updated=? WHERE id=?", (now(), a["id"]))
            out["purged"] += 1
            log.info("action %d: purged quarantined file %s", a["id"], q)
        except OSError as e:
            log.warning("action %d: cannot purge %s: %s", a["id"], q, e)
    prune_quarantine_dirs(ctx.cfg)
    con.commit()
    return out


def prune_quarantine_dirs(cfg):
    for drive in {os.path.splitdrive(r)[0] for r in cfg["general"]["roots"]}:
        qd = os.path.join(drive + os.sep, cfg["replace"]["quarantine_dirname"])
        if not os.path.isdir(qd):
            continue
        for d, _subdirs, _files in os.walk(qd, topdown=False):
            if d != qd and not os.listdir(d):
                try:
                    os.rmdir(d)
                except OSError:
                    pass


def brake_message() -> str:
    p = paths.brake_file()
    if not os.path.exists(p):
        return ""
    with open(p, encoding="utf-8") as fh:
        return fh.read().strip()


def release_brake() -> bool:
    p = paths.brake_file()
    if os.path.exists(p):
        os.remove(p)
        return True
    return False


def apply_brake(ctx: Context, new_corrupt: int) -> bool:
    """Set the safety brake if this run found suspiciously many new corrupt files."""
    limit = ctx.cfg["replace"]["abort_if_new_corrupt_over"]
    if new_corrupt <= limit:
        return False
    msg = (f"Safety brake: {new_corrupt} new corrupt files in one run (limit {limit}). Automatic replacement is "
           f"paused until you check the drives and release the brake.")
    with open(paths.brake_file(), "w", encoding="utf-8") as fh:
        fh.write(f"{dt.datetime.now():%Y-%m-%d %H:%M} {msg}\n")
    log.error(msg)
    return True


def plan_replacements(con, ctx: Context, act: bool, limit: int | None = None,
                      budget: Budget | None = None) -> list[dict]:
    """Decide (and, if act, perform) up to `limit` replacements. When the budget expires it stops
    between files, never in the middle of one."""
    cfg, rc = ctx.cfg, ctx.cfg["replace"]
    limit = rc["max_per_run"] if limit is None else limit
    if act and brake_message():
        return [{"outcome": "braked", "note": "Automatic replacement is paused by the safety brake. "
                                              "Release it on the Dashboard once you've checked."}]
    if act and cfg["smart"].get("enabled") and cfg["smart"].get("pause_replacements_if_failing"):
        bad = [d for d in smart.latest(con) if d["status"] == "failing"]
        if bad:
            names = ", ".join(f"{d['model']} ({d['disk']})" for d in bad)
            return [{"outcome": "braked", "note": f"Replacements paused: drive health reports a failing disk: {names}"}]
    agecut = now() - 3600 * rc["min_age_hours"]
    open_keys = {r[0] for r in con.execute(
        "SELECT pkey FROM actions WHERE status IN ('pending','needs_attention','failed','in_progress')")}
    cands = [r for r in con.execute(
        "SELECT * FROM files WHERE verdict='corrupt' AND mtime < ? ORDER BY (user_override IS NULL), mtime DESC",
        (agecut,)) if r["pkey"] not in open_keys]
    stamp = dt.date.today().isoformat()
    outcomes: list[dict] = []
    done = 0
    for f in cands:
        if act and budget is not None and budget.expired():
            outcomes.append({"path": f["path"], "outcome": "deferred", "note": "paused: continues next run"})
            continue
        if done >= limit:
            outcomes.append({"path": f["path"], "outcome": "deferred", "note": "per-run limit reached"})
            continue
        reason = f["probe_detail"] if f["probe_status"] == "corrupt" else (f["deep_detail"] or "marked by user")
        conn_id = cfg["general"]["roots"].get(f["root"], "")
        arr = ctx.arrs.get(conn_id)
        o = {"path": f["path"], "reason": reason, "service": ctx.conn_name(conn_id)}
        if not arr:
            outcomes.append({**o, "outcome": "needs_attention", "note": "no working Sonarr/Radarr connection for this library"})
            continue
        try:
            m = arr.match(f["path"])
        except ApiError as e:
            outcomes.append({**o, "outcome": "error", "note": str(e)})
            continue
        if not m:
            o.update(outcome="needs_attention", note=f"file is not tracked by {arr.name}; replace it by hand")
            outcomes.append(o)
            if act:
                _record(con, f, None, conn_id, reason, None, "needs_attention", 0, o["note"])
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
        strikes = con.execute("SELECT COUNT(*) FROM actions WHERE item_key=? AND status NOT IN ('restored','rolled_back')",
                              (item_key,)).fetchone()[0]
        if strikes >= rc["max_strikes"]:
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
                                     + (" (and blocklist the bad release: 2nd time)" if strikes else "")})
            continue
        res = replace_one(con, ctx, arr, f, m, conn_id, reason, item_key, strikes, stamp)
        outcomes.append({**o, **res})
        if res["outcome"] == "replaced":
            done += 1
    return outcomes


def replace_one(con, ctx, arr, f, m, conn_id, reason, item_key, strikes, stamp) -> dict:
    """One replacement as a journaled sequence: quarantine -> delete in Sonarr/Radarr -> search.
    The stage is saved before each step so an interruption can be rolled back or finished."""
    qpath = quarantine_path_for(ctx.cfg, f["path"], stamp)
    aid = _record(con, f, m, conn_id, reason, qpath, "in_progress", strikes + 1, "", item_key, stage="start")

    def set_stage(s):
        con.execute("UPDATE actions SET stage=?, updated=? WHERE id=?", (s, now(), aid))
        con.commit()

    def roll_back(msg):
        con.execute("UPDATE actions SET status='rolled_back', note=?, updated=? WHERE id=?", (msg, now(), aid))
        con.commit()
        return {"outcome": "error", "note": msg}

    note = []
    if strikes:
        try:
            note.append(arr.blocklist_release_of(f["path"], m["parent_id"], m["item_ids"]))
        except ApiError as e:
            note.append(f"blocklisting failed: {e}")
    try:
        os.makedirs(os.path.dirname(qpath), exist_ok=True)
        if os.path.exists(qpath):
            raise OSError(f"quarantine target already exists: {qpath}")
        set_stage("quarantining")
        os.rename(f["path"], qpath)  # same drive: instant
        set_stage("quarantined")
    except OSError as e:
        return roll_back(f"could not quarantine: {e}")
    try:
        arr.delete_file(m["file_id"])
    except ApiError as e:
        os.rename(qpath, f["path"])
        return roll_back(f"{arr.name} refused the delete ({e}); file put back")
    set_stage("deleted")
    try:
        with open(qpath + ".json", "w", encoding="utf-8") as fh:
            json.dump({"original_path": f["path"], "service": arr.name, "label": m["label"], "reason": reason,
                       "quarantined": dt.datetime.now().isoformat(timespec="seconds"), "ids": m}, fh, indent=2)
    except OSError:
        pass
    status = "pending"
    try:
        arr.ensure_monitored(m["item_ids"])
        arr.search(m["item_ids"])
        note.append("search started")
    except ApiError as e:
        status = "needs_attention"
        note.append(f"deleted, but starting the search failed: {e}")
    if strikes:
        note.append(f"bad copy #{strikes + 1} of this item - please check it")
    con.execute("UPDATE actions SET status=?, stage='searched', note=?, updated=? WHERE id=?",
                (status, "; ".join(note), now(), aid))
    con.execute("DELETE FROM files WHERE pkey=?", (f["pkey"],))
    con.commit()
    log.warning("REPLACED (%s) %s -> quarantine; %s", m["label"], f["path"], "; ".join(note))
    return {"outcome": "replaced", "note": "; ".join(note), "action_id": aid, "strike": strikes + 1}


def _record(con, f, m, conn_id, reason, qpath, status, strike, note, item_key=None, stage=None) -> int:
    cur = con.execute(
        """INSERT INTO actions(pkey,path,service,item_key,parent_id,item_ids,file_id,label,reason,quarantine_path,
           status,strike,created,updated,note,stage) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (f["pkey"], f["path"], conn_id, item_key, m and m["parent_id"], json.dumps(m["item_ids"]) if m else None,
         m and m["file_id"], m and m["label"], reason, qpath, status, strike, now(), now(), note, stage))
    con.commit()
    return cur.lastrowid


def quarantine_list(con) -> list[dict]:
    out = []
    for a in con.execute("SELECT * FROM actions WHERE quarantine_path IS NOT NULL "
                         "AND status NOT IN ('purged','restored','rolled_back','in_progress') ORDER BY id DESC").fetchall():
        size = os.path.getsize(a["quarantine_path"]) if os.path.exists(a["quarantine_path"]) else 0
        out.append({**dict(a), "size": size})
    return out


def restore_action(con, ctx: Context, action_id: int) -> str:
    """Move a quarantined file back and ask Sonarr/Radarr to rescan. Returns a message."""
    a = con.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
    if not a or not a["quarantine_path"]:
        raise ValueError(f"No quarantined file for #{action_id}.")
    q, orig = a["quarantine_path"], a["path"]
    if not os.path.exists(q):
        raise ValueError(f"The quarantined file is gone: {q}")
    dest = orig
    if os.path.exists(dest):
        base, ext = os.path.splitext(orig)
        dest = f"{base}.restored{ext}"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    os.rename(q, dest)
    if os.path.exists(q + ".json"):
        os.remove(q + ".json")
    con.execute("UPDATE actions SET status='restored', updated=?, note=COALESCE(note,'')||'; restored by user' "
                "WHERE id=?", (now(), a["id"]))
    con.commit()
    msg = f"Restored to {dest}."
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

    def __init__(self, wait: float = 0.0):
        self.f = open(os.path.join(paths.sub("state"), "run.lock"), "a+")
        self.wait = wait        # a real run retries briefly: the window may be checking the lock right then

    def __enter__(self):
        import msvcrt
        until = time.time() + self.wait
        while True:
            try:
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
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


def request_stop() -> None:
    """Ask the run going on in another FrameMedic process (e.g. the nightly task) to stop gracefully."""
    try:
        with open(paths.stop_request_file(), "w", encoding="utf-8") as f:
            f.write(str(now()))
    except OSError:
        pass


def stop_requested() -> bool:
    return os.path.exists(paths.stop_request_file())


def clear_stop_request() -> None:
    try:
        os.remove(paths.stop_request_file())
    except OSError:
        pass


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


RUN_KINDS = {"full": None, "quick": {"probe"}, "deep": {"deep"}, "checksums": {"hash", "verify"}}


def run(ctx: Context, report_only: bool = False, minutes: float | None = None,
        sample: int | None = None, respect_hours: bool = True, quick_only: bool = False,
        only: str | None = None) -> dict:
    """One run. With respect_hours (the scheduled task), work stops at the end of FrameMedic active
    hours and continues at the next window; outside active hours it does nothing."""
    ctx.validate()
    mode = "report" if report_only else ctx.cfg["mode"]
    sched = ctx.cfg["schedule"]
    proc.ABORT.clear()
    with RunLock(wait=5):
        clear_stop_request()          # a stale request from an earlier run must not stop this one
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
            if mode == "replace":
                recover_interrupted_replacements(con, ctx)
            if ctx.cfg["smart"].get("enabled"):
                ctx.progress("drives", 0, 0, "Checking drive health")
                try:
                    smart.record(con, smart.scan(ctx.tools.get("smartctl", "")))
                except Exception as e:
                    log.warning("drive health check failed: %s", e)
            stats.update(sync_inventory(con, ctx))
            keys = None
            if sample is not None:
                allk = [r[0] for r in con.execute("SELECT pkey FROM files")]
                keys = random.sample(allk, min(sample, len(allk)))
            stats["plex_flagged"] = sync_plex(con, ctx)
            try:
                sync_runtimes(con, ctx)
                apply_runtime_checks(con, ctx)
            except Exception as e:
                log.warning("runtime check skipped: %s", e)
            if keys is not None:
                flagged = [r[0] for r in con.execute("SELECT pkey FROM files WHERE plex_flag IS NOT NULL")]
                keys = list(dict.fromkeys(flagged + keys))
            limit = ctx.cfg["replace"]["max_per_run"]
            outcomes: list[dict] = []
            # Replace what earlier runs found first, so a window that's full of checks can't starve them.
            if mode == "replace" and not budget.expired():
                ctx.progress("replace", 0, 0, "Following up earlier replacements")
                stats.update(follow_up_actions(con, ctx))
                try:
                    ctx.progress("replace", 0, 0, "Replacing corrupt files found earlier")
                    outcomes += plan_replacements(con, ctx, True, limit, budget)
                except ApiError as e:
                    outcomes.append({"outcome": "braked", "note": f"Sonarr/Radarr error: {e}"})
            rec.save(stats, force=True)
            if quick_only:
                only = "quick"
            n = store.start_queued_rechecks(con)
            if n:
                log.info("%d file(s) you asked to check again go first", n)
            run_checks(con, ctx, budget, keys, rec, stats, kinds=RUN_KINDS.get(only or "full"))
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
                apply_brake(ctx, len(stats["new_corrupt"]))
            used = sum(1 for o in outcomes if o.get("outcome") == "replaced")
            if not budget.expired():
                try:
                    ctx.progress("replace", 0, 0, "Planning replacements")
                    outcomes += plan_replacements(con, ctx, mode == "replace", max(0, limit - used), budget)
                except ApiError as e:
                    outcomes.append({"outcome": "braked", "note": f"Sonarr/Radarr error: {e}"})
            stats["outcomes"] = outcomes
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
            log.info("=== run %s after %.1f min: quick %d, deep %d, new corrupt %d, new suspect %d%s ===",
                     status, stats["minutes"], stats["probed"], stats["deep_checked"], len(stats["new_corrupt"]),
                     len(stats["new_suspect"]), (f"; {stats['abandoned']} unfinished check(s) left for next time"
                                                if stats.get("abandoned") else ""))
            ctx.progress("done", 1, 1, "Finished")
            return stats
        finally:
            proc.ABORT.clear()
            clear_stop_request()
            con.close()


def quarantine_junk(cfg, path: str) -> str:
    """Move a junk file into the quarantine folder (same drive), with a note of where it came from."""
    stamp = dt.date.today().isoformat()
    q = quarantine_path_for(cfg, path, os.path.join("junk", stamp))
    os.makedirs(os.path.dirname(q), exist_ok=True)
    if os.path.exists(q):
        raise OSError(f"already in quarantine: {q}")
    os.rename(path, q)
    with open(q + ".json", "w", encoding="utf-8") as fh:
        json.dump({"original_path": path, "moved": dt.datetime.now().isoformat(timespec="seconds"),
                   "reason": "junk or leftover file in a library folder"}, fh, indent=2)
    return q


def check_one(ctx: Context, path: str, dense: bool = False) -> dict:
    """Check a single file (not stored). For the 'Check a file' tool."""
    if not ctx.tools["ffprobe"] or not ctx.tools["ffmpeg"]:
        raise SetupError("ffmpeg and ffprobe were not found; set their location in Settings > Tools.")
    p = checks.probe(ctx.cfg, path)
    out = {"probe": p}
    if p["status"] in ("ok", "suspect"):
        out["deep"] = checks.deep_check(ctx.cfg, path, p["duration"], p["info"], dense)
    return out


def tool_problems(tools: dict) -> list[dict]:
    """Required tools that weren't found, for the dashboard banner."""
    out = []
    if not tools.get("ffmpeg") or not tools.get("ffprobe"):
        missing = [n for n in ("ffmpeg", "ffprobe") if not tools.get(n)]
        out.append({"tool": "FFmpeg", "missing": missing,
                    "why": "FrameMedic needs ffmpeg and ffprobe to read and check video files.",
                    "links": [("ffmpeg.org/download", "https://ffmpeg.org/download.html"),
                              ("Windows builds (gyan.dev)", "https://www.gyan.dev/ffmpeg/builds/")],
                    "hint": "or run: winget install Gyan.FFmpeg"})
    if not tools.get("smartctl"):
        out.append({"tool": "smartmontools", "missing": ["smartctl"],
                    "why": "FrameMedic needs smartctl to check drive health (SMART).",
                    "links": [("smartmontools.org", "https://www.smartmontools.org/wiki/Download")],
                    "hint": "or run: winget install smartmontools.smartmontools"})
    return out


def data_home_note() -> str:
    return f"{APP_ID} data folder: {paths.home()}"

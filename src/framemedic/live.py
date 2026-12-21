"""What a run is doing right now, for the window. A run keeps a small file up to date in the data folder
(state/progress.json): its stages, the step it's on and how far along that is, the files being checked at
this moment and what it has found so far. The window reads it, so the nightly run (another process) shows as
fully as a scan started from the window. The file is removed when the run ends.

Only ever best effort: a run never fails or waits because this file couldn't be written, and the window
trusts it only while the process that wrote it holds the run lock (a file left by a run that crashed is
ignored)."""
from __future__ import annotations

import json
import os
import threading
import time

from . import paths

FILE = "progress.json"
VERSION = 1

STAGE_LABELS = {"prep": "Getting ready", "new": "New and flagged files", "quick": "Quick checks",
                "deep": "Deep checks", "sums": "Checksums", "replace": "Replacements", "finish": "Wrapping up"}
TASK_STAGE = {"probe": "quick", "deep": "deep", "hash": "sums", "verify": "sums"}
SUB_LABELS = {"probe": "quick checks", "deep": "deep checks", "hash": "checksums", "verify": "checksums"}
STEP_NAMES = {"drives": "Drive health", "inventory": "Listing files", "plex": "Asking media servers",
              "replace": "Replacements"}


def path() -> str:
    return os.path.join(paths.sub("state"), FILE)


def plan(kinds: set | None, mode: str, sums: bool = True, scoped: bool = False) -> list[str]:
    """The stages a run goes through, in order, for the checks it runs (None: all of them). sums: checksums
    are switched on. scoped: a run that only checks new files (New files only, new downloads), so it has no
    separate stage for them: their checks show as the quick, deep and checksum stages themselves."""
    st = ["prep"] if scoped else ["prep", "new"]
    if kinds is None or "probe" in kinds:
        st.append("quick")
    if kinds is None or "deep" in kinds:
        st.append("deep")
    if sums and (kinds is None or kinds & {"hash", "verify"}):
        st.append("sums")
    st.append("replace" if mode == "replace" else "finish")
    return st


class Live:
    """The running run's side of the file. Every method is safe to call at any rate: writes are spaced out
    (at least MIN_GAP apart, except at a change of stage or a stop) and never raise. A small thread writes
    a heartbeat while the run is busy with something that reports nothing (a pause while a media server is
    transcoding, replacements, the drive check), so the window can tell the run is alive."""

    MIN_GAP = 1.0           # seconds between ordinary writes (failed ones too)
    HEARTBEAT = 10.0        # a write at least this often while the run is alive, even with nothing new

    def __init__(self, *, run_id, by: str, kind: str, sample, mode: str, until, until_kind, stages: list[str],
                 stats: dict, started: float | None = None, beat: bool = True):
        t = time.time() if started is None else started
        self.stats = stats
        self.outcomes: list = []        # (kept for callers; replacements are counted as they're made)
        self.replaced = 0
        self._last = 0.0
        self._dirty = False         # something changed that a spaced-out write skipped
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._path = path()         # (fixed for the run: never another data folder's)
        self.d = {"v": VERSION, "state": "running", "pid": os.getpid(), "run_id": run_id, "started": t,
                  "updated": t, "by": by, "kind": kind, "sample": sample, "mode": mode, "until": until,
                  "until_kind": until_kind, "stages": list(stages), "stage": stages[0] if stages else "",
                  "step": {"label": "Starting", "detail": "", "done": 0, "total": 0, "since": t},
                  "active": [], "note": "", "stopping": False, "stop_now": False, "stop_reason": "",
                  "status": "", "counts": {}, "_phase": ""}
        self.write(force=True)
        if beat:
            threading.Thread(target=self._beat, name="framemedic-progress", daemon=True).start()

    def _beat(self):
        while not self._done.wait(self.MIN_GAP):
            self.heartbeat()

    # ---- what the run tells it
    def stage(self, key: str, sub: str = "") -> None:
        if key in self.d["stages"] and (key, sub) != (self.d["stage"], self.d.get("substage", "")):
            self.d["stage"] = key
            self.d["substage"] = sub
            self.write(force=True)

    def check_stage(self, task: str, new_only: bool) -> None:
        """The stage for a check phase: new files' checks are part of the new-files stage when the run has one
        (with which check it's on), and otherwise their own quick, deep or checksum stage."""
        if new_only and "new" in self.d["stages"]:
            self.stage("new", SUB_LABELS[task])
        else:
            self.stage(TASK_STAGE[task])

    def step(self, label: str, done: int = 0, total: int = 0, detail: str = "") -> None:
        self.d["step"] = {"label": label, "detail": detail, "done": int(done or 0), "total": int(total or 0),
                          "since": time.time()}
        if not self.d["stopping"]:
            self.d["note"] = ""
        self.write(force=True)

    def tick(self, done: int, total: int | None = None, detail: str | None = None) -> None:
        s = self.d["step"]
        s["done"] = int(done or 0)
        if total is not None:
            s["total"] = int(total or 0)
        if detail is not None:
            s["detail"] = detail
        if self.d["note"] and not self.d["stopping"]:
            self.d["note"] = ""             # checks are finishing again: no longer paused
        self.write()

    def active(self, items: list[tuple[str, float]]) -> None:
        """The files being checked right now: (path, when its check started)."""
        new = [{"path": p, "since": round(t, 1)} for p, t in items]
        if new != self.d["active"]:
            self.d["active"] = new
            self.write()

    def note(self, text: str) -> None:
        if text != self.d["note"] and not self.d["stopping"]:
            self.d["note"] = text
            self.write(force=True)

    def stopping(self, text: str, now: bool = False) -> None:
        """The run is stopping (asked to, or out of time): text says what it's finishing; now: the checks in
        progress are being abandoned."""
        changed = not self.d["stopping"] or (now and not self.d["stop_now"])
        self.d["stopping"] = True
        self.d["stop_now"] = self.d["stop_now"] or now
        self.d["note"] = text
        self.write(force=changed)

    def stop_seen(self, reason: str) -> None:
        """The run noticed it has to stop (reason: "user", "hours" or "time"), perhaps before any check started.
        The reason is kept for the rest of the run."""
        if not self.d["stop_reason"]:
            self.d["stop_reason"] = reason if reason in ("user", "hours", "time") else "user"
            self.stopping("")

    def replaced_one(self) -> None:
        """A replacement was made (counted at once: the replacement stage can take a while)."""
        self.replaced += 1
        self.write()

    def checks_over(self) -> None:
        """No check is in progress any more: what a stop was waiting for is done."""
        self.d["active"] = []
        if self.d["stopping"]:
            self.d["note"] = ""
        self.write(force=True)

    def progress(self, phase: str, done: int, total: int, current: str = "") -> None:
        """Everything the run reports through ctx.progress."""
        if phase == "paused":
            self.note(current or "Paused")
        elif phase == "stopping":
            self.stopping(current or "Stopping", now=self.d["stop_now"])
        elif phase == "done":
            pass
        elif phase in STEP_NAMES:
            name = STEP_NAMES[phase]
            if phase == "replace" and self.d["stage"] == "finish":
                name = STAGE_LABELS["finish"]      # Report only: replacements are planned, not made
            if phase == self.d["_phase"] and self.d["step"]["label"] == name:
                self.tick(done, total, current)
            else:
                self.d["_phase"] = phase
                self.step(name, done, total, current)
        else:                                   # a check: run_checks has already started its step
            self.tick(done, total)

    def heartbeat(self) -> None:
        """Writes what a spaced-out write skipped, and now and then even with nothing new."""
        gap = time.time() - self._last
        if (self._dirty and gap >= self.MIN_GAP) or gap >= self.HEARTBEAT:
            self.write(force=True)

    def finish(self, status: str) -> None:
        """The run has ended: the file says so, then goes (an older version, or a copy left behind, would
        otherwise keep it)."""
        self._done.set()
        self.d.update(state="finished", status=status, active=[])
        self.write(force=True, final=True)
        try:
            with self._lock:
                os.remove(self._path)
        except OSError:
            pass                            # (being read right now: it says "finished", which is ignored)

    @property
    def finished(self) -> bool:
        return self.d["state"] == "finished"

    # ---- the file
    def _counts(self) -> dict:
        st = self.stats or {}
        replaced = self.replaced
        return {"probed": int(st.get("probed") or 0), "deep": int(st.get("deep_checked") or 0),
                "hashed": int(st.get("fingerprinted") or 0), "verified": int(st.get("verified") or 0),
                "new_corrupt": len(st.get("new_corrupt") or []), "new_suspect": len(st.get("new_suspect") or []),
                "replaced": replaced}

    def write(self, force: bool = False, final: bool = False) -> bool:
        t = time.time()
        if not force and t - self._last < self.MIN_GAP:
            self._dirty = True
            return False
        if not final and self.finished:
            return False
        with self._lock:
            if not final and self.finished:
                return False                # (finish() wrote and removed it while this waited)
            self._last = t                  # failed attempts are spaced out too: a run never waits on this
            self._dirty = True
            try:
                self.d["updated"] = t
                self.d["counts"] = self._counts()
                data = json.dumps({k: v for k, v in dict(self.d).items() if not k.startswith("_")})
                dest = self._path
                tmp = dest + ".tmp"
                try:
                    os.remove(tmp)          # a leftover (or anything else put there): never written through
                except FileNotFoundError:
                    pass
                with open(tmp, "x", encoding="utf-8") as f:
                    f.write(data)
                try:
                    os.replace(tmp, dest)
                except PermissionError:     # the window may be reading it at that very moment
                    time.sleep(0.01)
                    os.replace(tmp, dest)
                self._dirty = False
                return True
            except Exception:
                return False


class _Null:
    """Stands in when there's no live file (run_checks called on its own, as tests do)."""
    finished = True

    def __getattr__(self, name):
        return lambda *a, **k: None


NULL = _Null()


def read() -> dict | None:
    """The file as the last run left it, or None if there's none or it can't be read. Whether that run is still
    going is for the caller to confirm (engine.run_active, and the file's pid)."""
    try:
        with open(path(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("v") != VERSION:
        return None
    return d

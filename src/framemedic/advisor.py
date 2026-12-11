"""Setup check: things that are wrong with the setup, or could be better, in plain words.

Each finding is {"level": "problem" | "warning" | "tip", "text": ..., "page": <page to fix it> | None}.
Everything here is local and quick (no network calls); the scheduled-task lookup is cached."""
from __future__ import annotations

import ctypes
import datetime as dt
import os
import re
import shutil
import time

from . import active_hours, credstore, scheduler

_task_cache: dict = {"at": 0.0, "value": None}


def _task_status() -> dict:
    """Slow checks, cached: the scheduled task, and a tool report (it runs each tool once)."""
    if time.time() - _task_cache["at"] > 120 or _task_cache["value"] is None:
        try:
            _task_cache["value"] = scheduler.status()
        except Exception:
            _task_cache["value"] = {"installed": False, "error": True}
        try:
            from . import proc, settings as settings_mod
            _task_cache["tools"] = proc.tool_report(settings_mod.load()["tools"])
        except Exception:
            _task_cache["tools"] = None
        _task_cache["at"] = time.time()
    return _task_cache["value"]


def _major(version_line: str) -> str:
    m = re.search(r"version\s+n?(\d+)", version_line or "")
    return m.group(1) if m else ""


def task_cache_fresh() -> bool:
    return _task_cache["value"] is not None and time.time() - _task_cache["at"] <= 120


def refresh_task_status() -> None:
    _task_cache["at"] = 0.0


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def estimate_nights(summary: dict, s: dict) -> float | None:
    """How many active-hours windows the deep-check backlog still needs at the measured pace."""
    avg = (summary.get("timing") or {}).get("deep")
    left = (summary.get("backlog") or {}).get("deep_left", 0)
    if not avg or not left:
        return None
    workers = max(1, int(s["schedule"].get("workers", 2)))
    mins = active_hours.window_minutes(s["schedule"]["start_at"], s["schedule"].get("end_at")) or 24 * 60
    per_window = workers * mins * 60 / avg
    return left / per_window if per_window else None


def s_roots(s: dict) -> list[str]:
    from . import settings as settings_mod
    return list(settings_mod.library_roots(s))


def findings(s: dict, ctx, summary: dict, check_task: bool = True) -> list[dict]:
    out: list[dict] = []

    def add(level, text, page=None):
        out.append({"level": level, "text": text, "page": page})

    ui = s.get("ui", {})
    hidden_tips = set(ui.get("dismissed_tips") or [])

    def add_tip(tip_id, text, page=None):
        """Tips can be dismissed one by one, or turned off altogether (Settings > App)."""
        if ui.get("show_tips", True) and tip_id not in hidden_tips:
            out.append({"level": "tip", "text": text, "page": page, "id": tip_id})

    conns = [c for c in s["connections"] if c.get("enabled", True)]
    # demo data (tools/demo_data.py) uses invented folders and no keys: skip checks of this PC
    demo = os.environ.get("FRAMEMEDIC_DEMO") == "1"
    if demo:
        check_task = False
    # --- connections and libraries
    from . import settings as settings_mod
    if not settings_mod.library_roots(s):
        add("problem", "No library folders yet, so there's nothing to scan. Add Sonarr, Radarr or a folder.",
            "connections")
    for c in ([] if demo else conns):
        if settings_mod.connected(c):
            _, key_state = credstore.connection_key_for(c["id"], c.get("url", ""))
            if key_state == "missing":
                add("problem", f"{c['name']} has no API key saved; FrameMedic can't match or replace its files.",
                    "connections")
            elif key_state == "moved":
                add("problem", f"{c['name']}'s address changed since its API key was saved, so FrameMedic won't "
                    "send the key there. Edit the connection and enter the key again.", "connections")
        libs = [lib for lib in c.get("libraries", []) if lib.get("enabled", True)]
        if not libs:
            add("warning", f"{c['name']} has no library folders selected for scanning.", "connections")
        missing = [lib.get("local") or lib.get("path") for lib in libs
                   if (lib.get("local") or lib.get("path")) and not os.path.isdir(lib.get("local") or lib.get("path"))]
        if missing:
            what = "folder isn't" if len(missing) == 1 else f"{len(missing)} library folders aren't"
            add("problem", f"{c['name']}: library {what} reachable from this PC ({', '.join(missing)}). Drive offline, or "
                           "a different path on this PC?", "connections")
    old = [] if demo else credstore.unconfirmed(s)
    if old:
        add("problem", "Confirm the addresses of keys saved by an older version (" +
            ", ".join(label for _, label, _, _, _ in old) + "): FrameMedic doesn't use them until you do.",
            "connections")
    # --- free space on library drives (replacement downloads need room)
    seen = set()
    for root in ctx.cfg["general"]["roots"]:
        drive = os.path.splitdrive(root)[0] or root
        if drive in seen or not os.path.isdir(root):
            continue
        seen.add(drive)
        try:
            du = shutil.disk_usage(root)
        except OSError:
            continue
        if du.free < 50 * 1024 ** 3 or du.free / max(du.total, 1) < 0.03:
            add("warning", f"{drive} has only {du.free / 1024 ** 3:.0f} GB free; replacement downloads may fail.",
                None)
    # --- schedule
    sch = s["schedule"]
    if not sch.get("enabled"):
        add_tip("schedule_off", "Automatic runs are off. Turn on 'Run automatically every day' in Settings.", "settings")
    elif check_task:
        st = _task_status()
        if not st.get("installed") and not st.get("error"):
            add("problem", "Automatic runs are on, but the Windows scheduled task is missing.", "fix:task")
        elif st.get("installed"):
            other = scheduler.runs_other_copy(st)
            if other:
                gone = "" if os.path.exists(other) else " (that file no longer exists, so automatic runs fail)"
                add("problem" if gone else "warning",
                    f"The scheduled task starts a different copy of FrameMedic: {other}{gone}.", "fix:task")
    if sch.get("enabled") and sch.get("run_when_logged_off"):
        shares = [r for r in s_roots(s) if r.startswith("\\\\")]
        if shares:
            add("warning", "Runs while nobody is logged in usually can't reach network shares that need your "
                           f"sign-in ({shares[0]}). Those folders are skipped then; turn off 'Also run when "
                           "nobody is logged in' or make the share available to the task.", "settings")
    tools = _task_cache.get("tools") if check_task else None
    if tools:
        for name, r in tools.items():
            if r.get("custom_problem"):
                fallback = f"; using {r['path']} found automatically instead" if r.get("path") else ""
                add("warning", f"Your {name} location doesn't work ({r['custom_problem']}){fallback}.", "settings:tools")
        a, b = _major(tools["ffmpeg"].get("version", "")), _major(tools["ffprobe"].get("version", ""))
        if a and b and a != b:
            add("warning", f"ffmpeg (version {a}) and ffprobe (version {b}) are from different FFmpeg builds. Point both at "
                           "the same folder in Settings > App > Tools.", "settings:tools")
    mins = active_hours.window_minutes(sch["start_at"], sch.get("end_at"))
    if mins is not None and mins < 60:
        add("warning", f"Active hours are only {mins} minutes a day; large libraries will take a long time.", "settings")
    runs = summary.get("runs") or []
    if sch.get("enabled") and runs:
        last = runs[-1]["started"] or 0
        if time.time() - last > 2.5 * 86400:
            add("warning", f"No run since {dt.datetime.fromtimestamp(last):%Y-%m-%d}. Is the PC off at the start time? See "
                           "the Activity log.", "logs")
    # --- pace
    nights = estimate_nights(summary, s)
    if nights and nights > 30:
        unit = "nights" if mins else "days of continuous running"
        add_tip("slow_backlog", f"Deep checks need about {nights:.0f} more {unit}. Check more files at once, widen active hours "
                   "or turn on GPU decoding to speed up.", "settings")
    if not s["checks"].get("hwaccel"):
        add_tip("gpu_off", "GPU decoding is off. Turning it on makes HD/4K checks several times faster and leaves the "
                   "CPU free for your media server.", "settings")
    try:
        from . import updater
        msg = updater.auto_failure_notice()
    except Exception:
        msg = ""
    if msg:
        add("warning", msg, "about")
    if not s["replace"].get("brake_enabled", True):
        add("warning", "The safety brake is off: in Auto-replace, replacement carries on even if a run finds "
            "unusually many problems, and findings made while it's off aren't counted later. Turn it back on in "
            "Settings > Replacement.", "settings")
    # --- replacement mode
    corrupt = (summary.get("counts") or {}).get("corrupt", 0)
    if s["mode"] != "replace" and corrupt and conns:
        add_tip("report_mode", f"{corrupt} corrupt file(s) are waiting. Switch Mode to Auto-replace to have them replaced.", "settings")
    # --- optional features
    if not any(s.get(k, {}).get("enabled") for k in ("plex", "jellyfin", "emby")):
        add_tip("plex_off", "Connect Plex, Jellyfin or Emby to check the files it couldn't read first, and to pause "
                            "while it's transcoding.",
            "connections")
    if not s["fingerprint"].get("enabled"):
        add_tip("checksums_off", "Checksums are off, so silent corruption (bitrot) can't be detected.", "settings")
    # --- reachability (checked in the background; see health.py)
    if not demo:
        from . import health
        for r in health.failing(s):
            add("problem", f"Can't reach {r['name']}: {r['problem']}.", "connections")
    # --- drives
    drives = summary.get("drives") or []
    for d in drives:
        if d["status"] == "failing":
            add("problem", f"Drive {d['model'] or d['disk']} reports it's failing: {d['detail']}. Back it up; "
                           "replacements are paused.", "drives")
        elif d["status"] == "warning":
            add("warning", f"Drive {d['model'] or d['disk']}: {d['detail']}.", "drives")
    if ctx.tools.get("smartctl") and not is_admin() and drives and any("Windows]" in (d["detail"] or "") for d in drives):
        add_tip("smart_basic", "Some disks only have basic health data. Start FrameMedic as administrator once in a while "
                   "for full SMART readings.", "drives")
    order = {"problem": 0, "warning": 1, "tip": 2}
    out.sort(key=lambda f: order[f["level"]])
    return out

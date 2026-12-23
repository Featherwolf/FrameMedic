"""Setup check: things that are wrong with the setup, or could be better, in plain words.

Each finding is {"level": "problem" | "warning" | "tip", "text": ..., "page": <page to fix it> | None}. A page is a
sidebar page ("connections", "drives", "logs", "about"), "settings:<section title>" for the Settings section where
the cause is set, "settings:tools", or "fix:task" / "fix:task-create" (the scheduled task is set up again).
Everything here is local and quick (no network calls); the scheduled-task lookup is cached."""
from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import time

from . import active_hours, credstore, drives, proc, scheduler

_task_cache: dict = {"at": 0.0, "value": None}


def _task_status() -> dict:
    """Slow checks, cached: the scheduled task, and a tool report (it runs each tool once)."""
    if time.time() - _task_cache["at"] > 120 or _task_cache["value"] is None:
        try:
            if os.environ.get("FRAMEMEDIC_DEMO") == "1":     # screenshots and tests: never this PC's real task
                _task_cache["value"] = {"installed": True, "state": "Ready"}
            else:
                _task_cache["value"] = scheduler.status()
        except Exception:
            _task_cache["value"] = {"installed": False, "error": True}
        try:
            from . import settings as settings_mod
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
    return proc.is_admin()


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


def findings(s: dict, ctx, summary: dict, check_task: bool = True, held_libs: list | None = None) -> list[dict]:
    """held_libs: settings.libraries_holding_quarantine(s), when already worked out."""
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
            what = "its library folder" if len(missing) == 1 else f"{len(missing)} of its library folders"
            add("problem", f"{c['name']}: {what} can't be reached from this PC ({', '.join(missing)}). Is the drive "
                           "offline, or is the folder at another path on this PC (set under Connections)?",
                "connections")
    held = settings_mod.libraries_holding_quarantine(s) if held_libs is None else held_libs
    if held:
        where = f"the library folder {held[0]}" if len(held) == 1 else "the library folders " + ", ".join(held)
        add("problem", f"The quarantine folder is inside {where}, so nothing there is replaced. Choose one "
                       "outside every library.", "settings:Quarantine")
    if s.get("mode") == "replace" and not demo and (s.get("arr") or {}).get("health_gate", True):
        from .engine import health_waits
        for w in health_waits():          # (the latest Auto-replace run, within two days: no network here)
            if time.time() - w["at"] < 2 * 86400:
                add("warning", f"{w['name']} reported {w['why']} at the last scan, so {w['count']} replacement(s) "
                               f"wait for the next one. See {w['name']}'s System > Status.")
    if summary.get("confirm_stuck"):
        add("warning", f"Sonarr/Radarr couldn't confirm {summary['confirm_stuck']} replacement(s) for over a day; "
                       "the Replacements page says why.", "replacements")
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
        add_tip("schedule_off", "Automatic scans are off. Turn on 'Run automatically every day' in Settings > Schedule.",
                "settings:FrameMedic active hours")
    elif check_task:
        st = _task_status()
        if not st.get("installed") and not st.get("error"):
            add("problem", "Automatic scans are on, but their Windows scheduled task is missing.", "fix:task-create")
        elif st.get("installed"):
            other = scheduler.runs_other_copy(st)
            if other:
                gone = "" if os.path.exists(other) else " (that file no longer exists, so automatic scans fail)"
                add("problem" if gone else "warning",
                    f"The scheduled task starts a different copy of FrameMedic: {other}{gone}.", "fix:task")
    if sch.get("enabled") and sch.get("run_when_logged_off"):
        shares = [r for r in s_roots(s) if r.startswith("\\\\")]
        if shares:
            add("warning", "Scans while nobody is logged in usually can't reach network shares that need your "
                           f"sign-in ({shares[0]}), so those folders are skipped then. Turn off 'Also run when "
                           "nobody is logged in', or make the share available to the task.",
                "settings:FrameMedic active hours")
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
        add("warning", f"Active hours are only {mins} minutes a day, so a large library takes a long time to check.",
            "settings:FrameMedic active hours")
    runs = summary.get("runs") or []
    if sch.get("enabled") and runs:
        last = runs[-1]["started"] or 0
        if time.time() - last > 2.5 * 86400:
            add("warning", f"No scan since {dt.datetime.fromtimestamp(last):%Y-%m-%d}. Is the PC off at the start time? "
                           "The Activity log shows what happened.", "logs")
    # --- pace
    nights = estimate_nights(summary, s)
    if nights and nights > 30:
        unit = "nights" if mins else "days of continuous running"
        add_tip("slow_backlog", f"Deep checks need about {nights:.0f} more {unit}. To go faster, check more files at once "
                   "or decode on the GPU (Settings > Schedule > Speed and load), or widen active hours.",
                "settings:Speed and load")
    if not s["checks"].get("hwaccel"):
        add_tip("gpu_off", "Video is decoded on the CPU. Decoding on the GPU makes HD and 4K checks several times faster "
                   "and leaves the CPU free for your media server.", "settings:Speed and load")
    try:
        from . import updater
        msg = updater.auto_failure_notice()
    except Exception:
        msg = ""
    if msg:
        add("warning", msg, "about")
    if not s["replace"].get("brake_enabled", True):
        add("warning", "The safety brake is off, so Auto-replace carries on even when a scan finds unusually many "
            "problems (and what it finds meanwhile isn't counted when you turn it back on).", "settings:Safety brake")
    # --- replacement mode
    corrupt = (summary.get("counts") or {}).get("corrupt", 0) - summary.get("corrupt_restored", 0) \
        - summary.get("corrupt_unlinked", 0)             # (those that can be replaced, as on the Corrupt tile)
    if s["mode"] != "replace" and corrupt > 0 and conns and not summary.get("corrupt_unknown"):
        add_tip("report_mode", f"{corrupt:,} corrupt file{'s are' if corrupt != 1 else ' is'} waiting. Switch Mode to "
                f"Auto-replace to have {'them' if corrupt != 1 else 'it'} replaced.", "settings:Mode")
    # --- optional features
    if not any(s.get(k, {}).get("enabled") for k in ("plex", "jellyfin", "emby")):
        add_tip("plex_off", "Connect Plex, Jellyfin or Emby to check the files it couldn't read first, and to pause "
                            "while it's transcoding.",
            "connections")
    if not s["fingerprint"].get("enabled"):
        add_tip("checksums_off", "Checksums are off, so silent corruption (bitrot) can't be detected.",
                "settings:Silent corruption (checksums)")
    # --- reachability (checked in the background; see health.py)
    if not demo:
        from . import health
        for r in health.failing(s):
            add("problem", f"Can't reach {r['name']}: {r['problem']}.", "connections")
    # --- drives
    found = summary.get("drives") or []

    def reading(d) -> str:
        """The finding without the readings appended in brackets ("[14.6 TB, 38 C, ...; smartctl]")."""
        return re.sub(r"\s*\[[^\[\]]*\]\s*$", "", str(d.get("detail") or "")).strip().rstrip(".") or "see Drives"
    for d in found:
        if d["status"] == "failing":
            sm = s.get("smart", {})
            paused = ("replacements and automatic deletions are paused meanwhile"
                      if sm.get("enabled", True) and sm.get("pause_replacements_if_failing", True)
                      else "replacements carry on (drive checks are switched off in Settings > Integrity)"
                      if not sm.get("enabled", True)
                      else "replacements carry on (pausing them is switched off in Settings > Replacement)")
            if d.get("kind") == "missing":
                add("problem", f"{drives.title(d)} was failing and isn't connected any more. If it's gone for good, choose "
                               f"Forget this disk on the Drives page; {paused}.", "drives")
            else:
                add("problem", f"{drives.title(d)} reports it's failing ({reading(d)}). Back it up; {paused}.", "drives")
        elif d["status"] == "warning":
            add("warning", f"{drives.title(d)} needs watching: {reading(d)}. {drives.warning_advice(d)}", "drives")
    unread = sum(map(drives.needs_admin, found))
    if ctx.tools.get("smartctl") and not is_admin() and unread:
        add_tip("smart_basic", f"{unread} drive{'s' if unread != 1 else ''} had only Windows' basic check in the last 30 "
                               "days. The Drives page says how to read SMART from "
                               f"{'them' if unread != 1 else 'it'}.", "drives")
    order = {"problem": 0, "warning": 1, "tip": 2}
    out.sort(key=lambda f: order[f["level"]])
    return out

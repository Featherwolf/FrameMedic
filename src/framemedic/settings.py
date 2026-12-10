"""User settings: a JSON file in the data folder. API keys are NOT stored here (see credstore)."""
from __future__ import annotations

import copy
import json
import os
import uuid

from . import APP_ID, paths

DEFAULT_IGNORE_PATTERNS = [
    "Could not find ref with POC",
    "co located POCs unavailable",
    "Missing reference picture",
    "reference picture missing during reorder",
    "Last message repeated",
    "non monotonically increasing dts",
    "Non-monotonous DTS",
    "Invalid timestamps stream",
    "First slice in a frame missing",
]

DEFAULTS: dict = {
    "version": 1,
    # "report": find and report only. "replace": also replace corrupt files via Sonarr/Radarr.
    "mode": "report",
    "tools": {"ffmpeg": "", "ffprobe": "", "smartctl": ""},   # "" = find automatically
    # Each connection: {id, kind: sonarr|radarr, name, url, enabled,
    #                   libraries: [{path, local, enabled}]}  (path = as the Arr app sees it,
    #                   local = the same folder as this PC sees it; usually identical)
    "connections": [],
    "plex": {"enabled": False, "url": "http://127.0.0.1:32400", "flag_unanalysed": True},
    # FrameMedic active hours: runs start at start_at; with an end_at ("" = none) work pauses at
    # end_at and resumes at the next start. Windows may cross midnight (e.g. 22:00-06:00).
    "schedule": {
        "enabled": False, "start_at": "01:00", "end_at": "07:00",
        "grace_minutes": 3,          # at end_at, how long in-flight checks may take to finish
        "workers": 2, "priority": "below_normal", "pause_while_plex_transcoding": True,
        "run_when_logged_off": False,
    },
    "checks": {
        "extensions": [".mkv", ".mp4", ".m4v", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".mpg",
                       ".mpeg", ".webm", ".flv"],
        "skip_name_contains": ["-sample.", ".sample.", "-trailer.", "-featurette."],
        "min_file_age_minutes": 60,
        "new_file_days": 7,
        "deep_segments": 5,
        "deep_segments_new": 10,
        "segment_seconds": 6,
        "tail_offset_seconds": 30,
        "decode_threads": 2,
        "hwaccel": "d3d11va",
        "hwaccel_min_height": 1080,
        "hw_segment_timeout": 60,
        "segment_timeout": 300,
    },
    "thresholds": {
        "min_duration_seconds": 10,
        "deep_errors_corrupt": 20,
        "deep_errors_suspect": 5,
        "min_frame_ratio": 0.5,
        "require_audio": False,
        "audio_errors_forgiven_per_segment": 2,
        "ignore_patterns": DEFAULT_IGNORE_PATTERNS,
    },
    "replace": {
        "max_per_run": 5,
        "abort_if_new_corrupt_over": 25,
        "min_age_hours": 6,
        "max_strikes": 2,
        "replacement_timeout_hours": 96,
        "quarantine_dirname": f"{APP_ID}-quarantine",
        "quarantine_days": 14,
    },
    "recheck": {
        # deep-check unchanged files again after N days with new random sample points (0 = never)
        "ok_days": 0,
        # re-check files flagged "suspect" after N days (0 = never)
        "suspect_days": 14,
    },
    "smart": {"enabled": True, "pause_replacements_if_failing": True},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: str | None = None) -> dict:
    path = path or paths.settings_file()
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    sched = data.get("schedule") or {}
    if "stop_at" in sched and "end_at" not in sched:      # settings from 0.1.0
        sched["end_at"] = sched.pop("stop_at")
    sched.pop("max_runtime_minutes", None)
    return _merge(DEFAULTS, data)


def save(s: dict, path: str | None = None) -> None:
    path = path or paths.settings_file()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
    os.replace(tmp, path)


def new_connection(kind: str, name: str = "", url: str = "") -> dict:
    default_url = {"sonarr": "http://localhost:8989", "radarr": "http://localhost:7878"}[kind]
    return {"id": uuid.uuid4().hex[:12], "kind": kind, "name": name or kind.capitalize(),
            "url": url or default_url, "enabled": True, "libraries": []}


def library_roots(s: dict) -> dict[str, str]:
    """{local library folder: connection id} for every enabled library of every enabled connection."""
    roots: dict[str, str] = {}
    for c in s["connections"]:
        if not c.get("enabled", True):
            continue
        for lib in c.get("libraries", []):
            if lib.get("enabled", True) and (lib.get("local") or lib.get("path")):
                roots[os.path.normpath(lib.get("local") or lib["path"])] = c["id"]
    return roots


def path_maps(conn: dict) -> list[tuple[str, str]]:
    """[(path as the Arr app sees it, path as this PC sees it)] where they differ."""
    out = []
    for lib in conn.get("libraries", []):
        remote, local = lib.get("path") or "", lib.get("local") or ""
        if remote and local and os.path.normcase(os.path.normpath(remote)) != os.path.normcase(os.path.normpath(local)):
            out.append((remote, local))
    return out


def engine_config(s: dict, tools: dict[str, str]) -> dict:
    """The flat structure the scan engine works with."""
    return {
        "general": {"roots": library_roots(s), "ffmpeg": tools.get("ffmpeg", ""),
                    "ffprobe": tools.get("ffprobe", "")},
        "schedule": s["schedule"], "checks": s["checks"], "thresholds": s["thresholds"],
        "replace": s["replace"], "recheck": s["recheck"], "plex": s["plex"], "smart": s["smart"],
        "mode": s["mode"],
    }

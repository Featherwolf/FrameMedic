"""User settings: a JSON file in the data folder. API keys are NOT stored here (see credstore)."""
from __future__ import annotations

import copy
import json
import os
import re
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
    # Dolby Vision profile 7 (two-layer UHD Blu-ray remuxes): ffmpeg 7/8 report this for the
    # enhancement layer; it isn't damage (0.2.1)
    "PPS changed between slices",
    # HEVC with open GOPs (TV recordings, some WEB-DLs): after a jump into the file the pictures that refer
    # back past the jump can't be built; it comes with "Could not find ref with POC" above (0.2.1)
    "Error constructing the frame RPS",
]
# the built-in patterns before 0.2.1: saved lists made then get any newer built-in pattern added once
_BUILTIN_IGNORE_BEFORE_021 = DEFAULT_IGNORE_PATTERNS[:9]

DEFAULTS: dict = {
    "version": 1,
    # "report": find and report only. "replace": also replace corrupt files via Sonarr/Radarr.
    "mode": "report",
    "tools": {"ffmpeg": "", "ffprobe": "", "smartctl": ""},   # "" = find automatically
    # Each connection: {id, kind: sonarr|radarr, name, url, enabled, connected,
    #                   libraries: [{path, local, enabled}]}  (path = as the Arr app sees it,
    #                   local = the same folder as this PC sees it; usually identical).
    # connected=False: its folders are scanned, but FrameMedic doesn't talk to Sonarr/Radarr at all.
    "connections": [],
    # Library folders scanned without any Sonarr/Radarr: [{path, enabled}]
    "folders": [],
    "plex": {"enabled": False, "url": "http://127.0.0.1:32400", "flag_unanalysed": True},
    # Jellyfin / Emby, like Plex (read, and asked to rescan a folder a file moved). paths: [{"server": its library folder, "local": the same on this PC}]
    "jellyfin": {"enabled": False, "url": "http://127.0.0.1:8096", "flag_unanalysed": True, "paths": []},
    "emby": {"enabled": False, "url": "http://127.0.0.1:8096", "flag_unanalysed": True, "paths": []},
    # SABnzbd: its history says whether a broken file's download had to be repaired (read only). Bazarr: asked to
    # search subtitles for a new copy that passed its check. Keys in Credential Manager (0.4.0)
    "sabnzbd": {"enabled": False, "url": "http://127.0.0.1:8080"},
    "bazarr": {"enabled": False, "url": "http://127.0.0.1:6767"},
    # Tdarr: files its workers have open aren't checked; each is checked once Tdarr is done with it; a broken file
    # it transcoded names the flow. Read only; its key is optional. paths: [{"server": Tdarr's, "local": this PC's}]
    "tdarr": {"enabled": False, "url": "http://127.0.0.1:8265", "paths": []},
    # notifications after a scan (0.4.0): counts only. The ntfy topic and the Discord webhook are kept in
    # Credential Manager, never here
    "notify": {"ntfy_on": False, "ntfy_server": "https://ntfy.sh", "discord_on": False,
               "on_corrupt": True, "on_attention": True, "on_brake": True, "on_drive": True},
    # Report broken download opens a site only if you've listed it here (addresses you typed)
    "report": {"my_sites": []},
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
        # a file renamed or moved (same content, proven by its fingerprint) keeps its check results
        "follow_renames": True,
        # a file moved to another folder unchanged (by you, Sonarr/Radarr or another program) is checked again,
        # unless its last deep check is newer than recheck_moved_days; off: it keeps its results like a rename
        "recheck_moved": False,
        "recheck_moved_days": 30,
        "new_file_days": 7,
        "deep_segments": 5,
        "deep_segments_new": 10,
        "segment_seconds": 6,
        "tail_offset_seconds": 30,
        "decode_threads": 2,
        "hwaccel": "d3d11va",
        "hwaccel_device": "",          # a GPU's name from gpu.adapters(); "" = the Windows default
        "hwaccel_min_height": 1080,
        # the order of the warning signs for deep checks, most important first (engine.RISK_TEXT has the keys)
        "deep_order": ["plex", "probe_suspect", "runtime", "corrupt_neighbour", "low_bitrate", "probe_warnings",
                       "corrupt_in_show"],
        "hw_segment_timeout": 60,
        "segment_timeout": 300,
        "zero_blocks_sampled": 16,   # quick check: 64 KB blocks read to spot zero-filled (unwritten) data
    },
    # Black / frozen picture and silent audio, detected in the deep-check samples (report only)
    "content": {"detect_black": True, "detect_frozen": True, "detect_silence": True, "share": 0.6},
    # Checksums against silent corruption (bitrot): a SHA-256 baseline once a file has passed its
    # checks, re-verified every verify_days. A changed checksum on an unmodified file is reported
    # as `changed_verdict` ("suspect" = report only, "corrupt" = replace automatically).
    "fingerprint": {"enabled": True, "verify_days": 90, "changed_verdict": "suspect"},
    # Compare each file's length with the runtime Sonarr/Radarr expect for it
    "runtime": {"enabled": True, "suspect_below": 0.5, "corrupt_below": 0.25},
    # Executables, shortcuts, partial downloads and leftover archives in library folders (listed only)
    "junk": {
        "enabled": True,
        "dangerous": [".exe", ".scr", ".bat", ".cmd", ".com", ".pif", ".lnk", ".url", ".js", ".jse", ".vbs",
                      ".vbe", ".wsf", ".hta", ".ps1", ".msi", ".jar", ".reg", ".dll"],
        "leftover": [".part", ".partial", ".!qb", ".crdownload", ".download", ".!ut", ".bc!", ".tmp", ".nzb",
                     ".rar", ".par2", ".zip", ".7z", ".r00", ".r01"],
    },
    "thresholds": {
        "min_duration_seconds": 10,
        "deep_errors_corrupt": 20,
        "deep_errors_suspect": 5,
        "min_frame_ratio": 0.5,
        "require_audio": False,
        "audio_errors_forgiven_per_segment": 2,
        "ignore_patterns": DEFAULT_IGNORE_PATTERNS,
        # the built-in patterns this settings file has been offered (so one you remove stays removed)
        "ignore_builtins_seen": list(DEFAULT_IGNORE_PATTERNS),
    },
    "replace": {
        "max_per_run": 5,
        # automatic replacements in any 24 hours, across runs (files you mark yourself don't count)
        "max_per_day": 10,
        # the safety brake: on unless you switch it off (Settings > Replacement)
        "brake_enabled": True,
        "abort_if_new_corrupt_over": 25,         # a run finds more new corrupt files than this
        "brake_same_message_files": 3,           # this many files flagged only for the same kind of message
        "min_age_hours": 6,
        "max_strikes": 2,
        "replacement_timeout_hours": 96,
        "quarantine_dirname": f"{APP_ID}-quarantine",
        # "drive": a quarantine folder at the top of each library's drive (files are moved, instantly);
        # "folder": one folder you choose (files on other drives are copied, verified, then removed)
        "quarantine_location": "drive",
        "quarantine_folder": "",
        # kept this many days after the new copy passed its own check, then deleted
        "quarantine_days": 14,
        # folders FrameMedic can't replace files in (no Sonarr/Radarr): "report" or "quarantine" (hold them)
        "without_arr": "report",
        # after FrameMedic moves a file (into quarantine, or back), Plex/Jellyfin/Emby rescan just that folder
        "refresh_media_servers": True,
    },
    # Sonarr/Radarr integrations, each optional (0.4.0 on)
    "arr": {
        # an episode or movie FrameMedic monitored so it could be searched is unmonitored again once replaced
        "restore_monitoring": True,
        # the download a broken file came from is blocklisted from the first replacement (always from the second)
        "blocklist_first": True,
        # no new replacements while Sonarr/Radarr's own health checks say it can't fetch a new copy
        "health_gate": True,
        # show how each replacement's download is getting on (read from the download queue)
        "queue_progress": True,
        # while FrameMedic is open: every N minutes, check files Sonarr/Radarr imported since (0 = off)
        "new_imports_minutes": 15,
        # tag series/movies with a broken file "framemedic-corrupt" in Sonarr/Radarr (it changes their data: off)
        "tag_broken": False,
    },
    "recheck": {
        # deep-check unchanged files again after N days with new random sample points (0 = never), spread evenly
        "ok_days": 365,
        "ok_days_041": True,          # (set: the 0.4.1 switch to yearly re-checks has been made once)
        # re-check files flagged "suspect" after N days (0 = never)
        "suspect_days": 14,
    },
    "smart": {"enabled": True, "pause_replacements_if_failing": True},
    # In-app updates from the project's GitHub releases
    # updates: checked at start-up and every check_every_hours while running; installed automatically only
    # if you turn auto_install on (it waits for scans to finish and gives you a minute to say Not now)
    "updates": {"check_on_start": True, "check_every_hours": 24, "auto_install": False, "include_betas": False},
    # The window and the Setup check
    "ui": {"close_to_tray": True, "show_tips": True, "dismissed_tips": [], "theme": "system", "setup_done": False,
           "last_seen_version": ""},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: str | None = None, filtered: bool = True) -> dict:
    path = path or paths.settings_file()
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    sched = data.get("schedule") or {}
    if "stop_at" in sched and "end_at" not in sched:      # settings from 0.1.0
        sched["end_at"] = sched.pop("stop_at")
    sched.pop("max_runtime_minutes", None)
    th = data.get("thresholds")
    if isinstance(th, dict) and isinstance(th.get("ignore_patterns"), list):
        # a saved ignore list gets each new built-in pattern once (one you removed yourself stays removed)
        marker = th.get("ignore_builtins_seen")
        if not (isinstance(marker, list) and marker and all(isinstance(x, str) for x in marker)):
            marker = _BUILTIN_IGNORE_BEFORE_021            # saved before 0.2.1, or unreadable
        seen = {x.lower() for x in marker}
        have = {x.lower() for x in th["ignore_patterns"] if isinstance(x, str)}
        for p in DEFAULT_IGNORE_PATTERNS:
            if p.lower() not in seen and p.lower() not in have:
                th["ignore_patterns"].append(p)
                have.add(p.lower())
        th["ignore_builtins_seen"] = list(DEFAULT_IGNORE_PATTERNS)
    rc = data.get("recheck")
    if isinstance(rc, dict) and not rc.get("ok_days_041"):
        # 0.4.1: OK files get new sample points yearly; a saved 0 was the old default (every save stores it), so
        # it's switched once; a 0 you choose from now on stays
        if not rc.get("ok_days"):
            rc["ok_days"] = 365
        rc["ok_days_041"] = True
    rep = data.get("report")
    if isinstance(rep, dict):
        rep.pop("sites", None)          # 0.3.0-beta.6 filled this from download history: never trusted
        if isinstance(rep.get("my_sites"), list):
            rep["my_sites"] = site_origins(rep["my_sites"])
    s = _merge(DEFAULTS, data)
    if filtered:
        _drop_key_folders(s)
    return s


def site_origins(entries) -> list[str]:
    """Indexer and tracker sites, each kept as its site only (https://host[:port]): an address pasted with an
    RSS path, an API key, a passkey or a user ID in it never keeps them."""
    from urllib.parse import urlsplit
    out = []
    for e in entries or []:
        if not isinstance(e, str) or not e.strip():
            continue
        e = e.strip()
        try:
            u = urlsplit(e if "://" in e else "https://" + e)
            host = (u.hostname or "").lower()
            port = u.port
        except ValueError:
            continue
        if not host or not re.fullmatch(r"[a-z0-9.-]{1,253}", host):
            continue
        scheme = u.scheme if u.scheme in ("http", "https") else "https"
        o = f"{scheme}://{host}" + (f":{port}" if port else "")
        if o not in out:
            out.append(o)
    return out


def _drop_key_folders(s: dict, keys: dict | None = None) -> bool:
    """Leave out saved library folders that share a run of their connection's key (an earlier version could
    save one from a server's reply), every time settings are read, so nothing ever uses them. keys: extra
    keys to check per connection id (a key just replaced). True if anything was left out."""
    try:
        from . import credstore
        from .clients import has_key_run
    except Exception:
        return False
    changed = False
    for c in s.get("connections", []):
        libs = c.get("libraries") if isinstance(c, dict) else None
        if not libs or not c.get("id"):
            continue
        try:
            check = [credstore.connection_key(c["id"])]
        except Exception:
            check = []
        check += [k for k in ((keys or {}).get(c["id"]) or []) if k]
        check = [k for k in check if k]
        if not check:
            continue
        keep = [lib for lib in libs if isinstance(lib, dict)
                and not any(has_key_run(f"{lib.get('path', '')} {lib.get('local', '')}", k) for k in check)]
        if len(keep) != len(libs):
            c["libraries"] = keep
            changed = True
    return changed


def save(s: dict, path: str | None = None) -> None:
    path = path or paths.settings_file()
    rep = s.get("report")
    if isinstance(rep, dict) and isinstance(rep.get("my_sites"), list):
        rep["my_sites"] = site_origins(rep["my_sites"])     # never a pasted RSS or API address, only its site
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
    os.replace(tmp, path)


def new_connection(kind: str, name: str = "", url: str = "") -> dict:
    default_url = {"sonarr": "http://localhost:8989", "radarr": "http://localhost:7878"}[kind]
    return {"id": uuid.uuid4().hex[:12], "kind": kind, "name": name or kind.capitalize(),
            "url": url or default_url, "enabled": True, "libraries": []}


def library_roots(s: dict) -> dict[str, str]:
    """{local library folder: connection id} for every enabled library of every enabled connection, plus
    folders scanned without Sonarr/Radarr (connection id "")."""
    roots: dict[str, str] = {}
    for c in s["connections"]:
        if not c.get("enabled", True):
            continue
        for lib in c.get("libraries", []):
            if lib.get("enabled", True) and (lib.get("local") or lib.get("path")):
                roots[os.path.normpath(lib.get("local") or lib["path"])] = c["id"]
    for f in s.get("folders", []):
        if f.get("enabled", True) and f.get("path"):
            roots.setdefault(os.path.normpath(f["path"]), "")
    return roots


def _real(p: str) -> str:
    """A folder's real location (links, junctions and mapped paths resolved), for comparing folders."""
    try:
        p = os.path.realpath(p)
    except OSError:
        pass
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))


def _inside(a: str, b: str) -> bool:
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def all_roots(s: dict) -> list[tuple[str, str]]:
    """(folder, connection id or "") for every enabled library folder, duplicates included."""
    out = []
    for c in s["connections"]:
        if c.get("enabled", True):
            for lib in c.get("libraries", []):
                if lib.get("enabled", True) and (lib.get("local") or lib.get("path")):
                    out.append((os.path.normpath(lib.get("local") or lib["path"]), c["id"]))
    for f in s.get("folders", []):
        if f.get("enabled", True) and f.get("path"):
            out.append((os.path.normpath(f["path"]), ""))
    return out


def owner_of(s: dict, path: str) -> str | None:
    """The connection that may act on a file, decided from today's folders (links and junctions
    resolved). None: the file isn't in any library folder now. "": a folder it's in isn't connected (scan
    only, or a plain folder), so it's never sent to Sonarr/Radarr."""
    return owner_lookup(s)(path)[0]


def owner_lookup(s: dict):
    """owner_of for many paths: the folders are resolved once. Returns path -> (owner as owner_of gives it, the
    (folder, connection id) pairs that hold the path)."""
    by_id = {c["id"]: c for c in s["connections"]}
    roots = [(_real(r), cid) for r, cid in all_roots(s)]

    def look(path: str):
        k = _real(path)
        hits = [(r, cid) for r, cid in roots if _inside(k, r)]
        if not hits:
            return None, hits
        if any(not cid or not connected(by_id.get(cid)) for _r, cid in hits):
            return "", hits
        deepest = max(len(r) for r, _ in hits)
        owners = {cid for r, cid in hits if len(r) == deepest}
        return (owners.pop() if len(owners) == 1 else ""), hits
    return look


def doubled_folders(s: dict, resolve: bool = True) -> tuple[list[str], list[str]]:
    """The library folders of a connected Sonarr/Radarr that are listed a second time, so that nothing in them is replaced
    (owner_of): (those only connected ones have, those also listed as scan only or without Sonarr/Radarr). resolve False
    (the window): the folders are compared as written, without looking at the disk."""
    by_id = {c["id"]: c for c in s["connections"]}
    at: dict[str, dict] = {}
    for r, cid in all_roots(s):
        at.setdefault(_real(r) if resolve else os.path.normcase(r), {})[cid] = r
    two, also = [], []
    for x in at.values():
        n = sum(connected(by_id.get(cid)) for cid in x)
        if n and len(x) > 1:
            (two if n == len(x) else also).append(next(iter(x.values())))
    return two, also


def in_doubled(s: dict, hits: list) -> bool:
    """Whether a file is in one of doubled_folders. hits: the folders that hold it, from owner_lookup."""
    by_id = {c["id"]: c for c in s["connections"]}
    at: dict[str, set] = {}
    for r, cid in hits:
        at.setdefault(r, set()).add(cid)
    return any(len(x) > 1 and any(connected(by_id.get(cid)) for cid in x) for x in at.values())


def doubled_texts(s: dict, resolve: bool = True) -> list[str]:
    """What doubled_folders means for you, and what to do."""
    out = []
    for folders, why, todo in zip(doubled_folders(s, resolve), (
            "more than one connection has {it}, so FrameMedic can't tell which Sonarr or Radarr to ask",
            "{it is} also listed as scan only, or without Sonarr or Radarr"), (
            "If it's one server under two addresses, remove the one you added last; otherwise untick the {folder} in all but one",
            "Untick {it} there to have broken files replaced")):
        n = len(folders)
        if n:
            where = folders[0] if n == 1 else \
                f"{n} library folders ({', '.join(folders[:2])}{f' and {n - 2} more' if n > 2 else ''})"
            text = f"Nothing is replaced in {{where}}: {why}. {todo}."
            out.append(text.format(where=where, **({"it": "it", "it is": "it's", "folder": "folder"} if n == 1 else
                                                   {"it": "them", "it is": "they're", "folder": "folders"})))
    return out


def folder_overlap(s: dict, path: str, skip_conn: str | None = None) -> str | None:
    """Why `path` can't be added as a library folder (it overlaps one already scanned, or holds the
    quarantine folder), or None. skip_conn: the connection being edited."""
    p = _real(path)
    for r, cid in all_roots(s):
        if skip_conn is not None and cid == skip_conn:
            continue
        o = _real(r)
        if _inside(p, o) or _inside(o, p):
            return f"It overlaps {r}, which is already scanned. Each folder can belong to only one library."
    rc = s["replace"]
    if rc.get("quarantine_location") == "folder" and rc.get("quarantine_folder"):
        q = _real(rc["quarantine_folder"])
        if _inside(q, p):
            return "It contains the quarantine folder; Sonarr/Radarr would see quarantined files there."
        if _inside(p, q):
            return "It's inside the quarantine folder."
    d = p
    while True:                               # the folder itself or any folder above it
        if os.path.basename(d).lower() == rc.get("quarantine_dirname", "").lower() or \
                os.path.exists(os.path.join(d, ".framemedic-quarantine")):
            return "It's inside a FrameMedic quarantine folder."
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def holds_quarantine(s: dict, path: str) -> bool:
    """The chosen quarantine folder is inside this folder (not the folder itself). Such a library folder is
    scanned without the quarantine folder, but Sonarr/Radarr can see what's quarantined there."""
    rc = s["replace"]
    if rc.get("quarantine_location") != "folder" or not rc.get("quarantine_folder"):
        return False
    q, p = _real(rc["quarantine_folder"]), _real(path)
    return q != p and _inside(q, p)


def library_problem(s: dict, path: str) -> str | None:
    """Why a library folder can't be scanned at all, or None: it is, or is inside, a quarantine folder. One that
    only holds the quarantine folder is scanned without it (see holds_quarantine)."""
    rc = s["replace"]
    if rc.get("quarantine_location") == "folder" and rc.get("quarantine_folder") and \
            _inside(_real(path), _real(rc["quarantine_folder"])):
        return "It's inside the quarantine folder."
    return folder_overlap({"connections": [], "folders": [], "replace": {**rc, "quarantine_location": "drive"}},
                          path)


def libraries_holding_quarantine(s: dict) -> list[str]:
    """The library folders the chosen quarantine folder is inside of."""
    return [r for r in library_roots(s) if holds_quarantine(s, r)]


def in_quarantine(s: dict, path: str) -> bool:
    """Is this path inside a FrameMedic quarantine folder (a drive's, the chosen one, or any marked one)?"""
    rc = s["replace"]
    p = _real(path)
    if rc.get("quarantine_location") == "folder" and rc.get("quarantine_folder") and \
            _inside(p, _real(rc["quarantine_folder"])):
        return True
    d = os.path.dirname(p)
    while True:
        if os.path.basename(d).lower() == rc.get("quarantine_dirname", "").lower() or \
                os.path.exists(os.path.join(d, ".framemedic-quarantine")):
            return True
        parent = os.path.dirname(d)
        if parent == d:
            return False
        d = parent


def quarantine_folder_problem(s: dict, folder: str) -> str | None:
    """Why a folder can't be the quarantine folder, or None. Not a drive's top level, not inside a library
    folder (Sonarr/Radarr would see the files) and not containing one. Links and junctions are resolved."""
    if not folder:
        return "Choose a folder."
    f = _real(folder)
    drive, rest = os.path.splitdrive(f)
    if not rest.strip("\\/"):
        return "Choose a folder, not the top of a drive."
    for r, _cid in all_roots(s):
        lib = _real(r)
        if _inside(f, lib):
            return f"It's inside the library folder {r}; Sonarr/Radarr would see the quarantined files there."
        if _inside(lib, f):
            return f"It contains the library folder {r}."
    return None


def connected(c: dict | None) -> bool:
    """Does FrameMedic talk to this Sonarr/Radarr (so it can replace files in its folders)?"""
    return bool(c and c.get("enabled", True) and c.get("connected", True))


def replaced_by(s: dict, cid: str | None) -> tuple[str, str]:
    """What happens to a broken file in a library folder of connection `cid`, for display: (label, kind).
    kind "arr": that Sonarr/Radarr gets a new copy (in Auto-replace mode); "scan": its Sonarr/Radarr is set to
    scan only; "none": a folder without Sonarr/Radarr. Either way the last two are reported, not replaced."""
    if not cid:
        return "No Sonarr/Radarr", "none"
    c = next((c for c in s["connections"] if c["id"] == cid), None)
    if not connected(c):
        return "Scan only", "scan"
    return (c.get("name") or str(c.get("kind", "")).title() or "Sonarr/Radarr"), "arr"


def status_lookup(s: dict, usable: set | None = None):
    """path -> (label, kind): who gets a new copy of a broken file at that path, by exactly the rules used when
    acting (owner_of). usable: the connections FrameMedic can reach now (a key saved for their address); one it
    can't is shown as kind "nokey". kind "overlap": folders of two connections hold it, so neither is asked."""
    look = owner_lookup(s)
    by_id = {c["id"]: c for c in s["connections"]}
    held = [_real(r) for r in libraries_holding_quarantine(s)]    # (the planner never replaces from these)

    def status(path: str) -> tuple[str, str]:
        owner, hits = look(path)
        if owner and held and any(_inside(_real(path), r) for r in held):
            return "Holds quarantine", "held"
        if owner:
            if usable is not None and owner not in usable:
                return replaced_by(s, owner)[0] + " (can't reach)", "nokey"
            return replaced_by(s, owner)
        if owner is None:
            return "Not in a library", "none"
        if any(not cid for _r, cid in hits):
            return "No Sonarr/Radarr", "none"
        if any(not connected(by_id.get(cid)) for _r, cid in hits):
            return "Scan only", "scan"
        return "Overlapping folders", "overlap"
    return status


def root_status(s: dict, usable: set | None = None) -> dict[str, tuple[str, str]]:
    """{library folder (normalised, case-folded): status_lookup's answer for that folder} for every folder."""
    status = status_lookup(s, usable)
    return {os.path.normcase(os.path.normpath(r)): status(r) for r in library_roots(s)}


# Who replaces what, worked out in the background (it reads the folders on disk: a share that's offline can take
# a while) and kept for the window, which only ever reads this copy: {"key", "roots", "files", "gen"}
_FOLDER_STATUS: dict = {"key": None, "roots": {}, "files": {}, "gen": 0}


def _folder_status_key(s: dict, usable) -> str:
    rc = s.get("replace") or {}
    return json.dumps({"c": s.get("connections"), "f": s.get("folders"),
                       "q": [rc.get(k) for k in ("quarantine_location", "quarantine_folder", "quarantine_dirname")],
                       "u": sorted(usable) if usable is not None else None}, sort_keys=True, default=str)


def folder_status(s: dict, usable, paths=()) -> dict:
    """Work out (on disk) who replaces each library folder and each of `paths` (the flagged files), keep it for the
    window, and return it: {"roots": {folder key: (label, kind)}, "files": {path key: (label, kind)}}. Not on the
    window's thread."""
    from .util import key_of
    status = status_lookup(s, usable)
    roots = {os.path.normcase(os.path.normpath(r)): status(r) for r in library_roots(s)}
    files = {key_of(p): status(p) for p in paths}
    key = _folder_status_key(s, usable)
    if (key, roots, files) != (_FOLDER_STATUS["key"], _FOLDER_STATUS["roots"], _FOLDER_STATUS["files"]):
        _FOLDER_STATUS.update(key=key, roots=roots, files=files, gen=_FOLDER_STATUS["gen"] + 1)
    return {"roots": roots, "files": files}


def cached_folder_status(s: dict, usable) -> dict | None:
    """The last folder_status for these settings, or None (not worked out yet, or the folders changed since).
    Reads nothing on disk: for the window."""
    if _FOLDER_STATUS["key"] != _folder_status_key(s, usable):
        return None
    return {"roots": _FOLDER_STATUS["roots"], "files": _FOLDER_STATUS["files"]}


def folder_status_generation() -> int:
    return _FOLDER_STATUS["gen"]


CHECKING = ("Checking...", "unknown")


REPLACED_TIP = {"arr": "Sonarr/Radarr gets a new copy of a broken file here (in Auto-replace mode)",
                "scan": "This Sonarr/Radarr is set to scan only: broken files here are reported, not replaced",
                "none": "No Sonarr/Radarr for this folder: broken files here are reported, not replaced",
                "nokey": "FrameMedic can't reach this Sonarr/Radarr (its key isn't saved for its address): broken "
                         "files are reported until you fix it under Connections",
                "overlap": "Folders of more than one connection hold this file, so none is asked to replace it: "
                           "broken files here are reported",
                "held": "The quarantine folder is inside this library, so nothing here is replaced until it's "
                        "moved out (Settings > Replacement > Quarantine)",
                "unknown": "Being worked out in the background; shown in a moment"}


def unlinked_roots(s: dict) -> list[str]:
    """Library folders whose files FrameMedic can't have replaced (no connected Sonarr/Radarr), so that you choose what
    happens to them. Not those in a folder that's listed twice: there they're only reported (see doubled_texts)."""
    by_id = {c["id"]: c for c in s["connections"]}
    doubled = [os.path.normcase(r) for r in sum(doubled_folders(s, resolve=False), [])]
    return [r for r, cid in library_roots(s).items()
            if not connected(by_id.get(cid)) and not any(_inside(os.path.normcase(r), d) for d in doubled)]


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
        "replace": s["replace"], "arr": s["arr"], "recheck": s["recheck"], "plex": s["plex"], "smart": s["smart"],
        "jellyfin": s["jellyfin"], "emby": s["emby"],
        "content": s["content"], "fingerprint": s["fingerprint"], "runtime": s["runtime"], "junk": s["junk"],
        "mode": s["mode"],
    }


MEDIA_SERVERS = ("plex", "jellyfin", "emby")


def media_maps(s: dict, kind: str) -> list[tuple[str, str]]:
    """(server folder, this PC's folder) pairs of a Jellyfin/Emby server."""
    return [(p.get("server", ""), p.get("local", "")) for p in (s.get(kind, {}).get("paths") or [])
            if isinstance(p, dict) and p.get("server") and p.get("local")]


def media_servers_on(s: dict) -> list[str]:
    """The media servers in use (Plex, Jellyfin, Emby)."""
    return [k for k in MEDIA_SERVERS if s.get(k, {}).get("enabled")]

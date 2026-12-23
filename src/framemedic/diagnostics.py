"""Export logs to get help with a problem: one zip with FrameMedic's logs and a summary of this setup.

Two kinds:

- De-identified (the default, meant for sharing, such as on a GitHub issue): file and folder names, server
  addresses and names, connection, site and media titles, the Windows user and computer names, email addresses
  and IP addresses are replaced by placeholders. The same thing always gets the same placeholder, so the log
  still reads in order ("<folder 3>\\<file 12>.mkv failed its check, then was replaced"). Drive letters, file
  types, FrameMedic's own messages, versions and settings values stay: they're what helps find a problem.
- Complete: the logs as written, for your own use or for someone you trust with your file names.

API keys and tokens are removed from both. Nothing is sent anywhere: the zip is saved for you to look at and
attach yourself."""
from __future__ import annotations

import datetime
import json
import ntpath
import os
import platform
import re
import sqlite3
import zipfile
from urllib.parse import urlsplit

from . import __version__, paths

# folder names that say nothing about you and help read a log
_KEEP = {"users", "public", "appdata", "local", "roaming", "temp", "program files", "program files (x86)",
         "programdata", "windows", "framemedic", "framemedic-quarantine", "logs", "state", "reports", "tmp",
         "tv", "tv shows", "shows", "series", "movies", "films", "anime", "documentaries", "music", "videos",
         "video", "media", "library", "libraries", "downloads", "download", "complete", "completed",
         "incomplete", "data", "share", "shares", "nas", "specials", "special", "extras", "featurettes",
         "behind the scenes", "deleted scenes", "trailers", "subs", "subtitles", "quarantine", "junk", "bin",
         "ffmpeg", "smartmontools", "recycle.bin", "$recycle.bin"}
# file names that are FrameMedic's or its tools', not yours
_KEEP_FILES = {"ffmpeg.exe", "ffprobe.exe", "smartctl.exe", "framemedic.exe", "framemedic-portable.exe",
               "framemedic-setup.exe", "framemedic.log", "activity.log", "library.db", "settings.json", "update.json"}
_SEASON = re.compile(r"(?i)^(season|series|staffel|saison|temporada|seizoen)[ ._-]*\d{1,4}$|^s\d{1,3}$")
# extensions FrameMedic deals with; a known one ends a file name inside a log line
_EXTS = ("mkv", "mp4", "m4v", "avi", "ts", "m2ts", "mts", "wmv", "mov", "webm", "mpg", "mpeg", "flv", "vob",
         "iso", "ogm", "divx", "3gp", "srt", "ass", "ssa", "sub", "idx", "nfo", "jpg", "png", "txt", "part",
         "partial", "tmp", "exe", "dll", "log", "db", "json", "html", "pdf", "zip", "py")
_EXT_RE = re.compile(r"\.(%s)(?![A-Za-z0-9])" % "|".join(_EXTS), re.I)
_ILLEGAL = set('<>:"|?*\r\n')                     # never in a Windows file or folder name
_WIN_START = re.compile(r'(?<![A-Za-z0-9])([A-Za-z]:)(?=[\\/])|(\\\\[^\\<>:"|?*\r\n\s]+)(?=[\\\s"\')\],;]|$)'
                        r'|(?<![\w:/])(//[A-Za-z0-9][A-Za-z0-9._-]*)(?=/)')
_POSIX_START = re.compile(r'(?:(?<=^)|(?<=[\s\'"(\[=]))/(?=[A-Za-z0-9._ -]+/)')
_URL = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]{1,15}://[^\s\"'<>]+")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)")
_IPV6 = re.compile(r"(?i)(?<![0-9a-f:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![0-9a-f:])")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SECRET_PARAM = re.compile(r"(?i)\b(api[_-]?key|apikey|x-api-key|x-plex-token|token|passkey|password|authorization"
                           r"|access_token|auth)(\"?'?\s*[=:]\s*\"?'?)(?!\*\*\*)[^\s\"'&,;)]+")
_HEX32 = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])")
_PLACEHOLDER = re.compile(r"<(?:folder|file|server|share|site|title|connection|drive id|ip|email|user|computer)"
                          r"(?: \d+)?>")


class Deidentifier:
    """Replaces what could identify you or your library with stable placeholders (see the module text)."""

    def __init__(self, known_paths=(), names=(), hosts=(), sites=(), secrets=(), user="", computer="", drives=()):
        self.secrets = sorted({s for s in secrets if isinstance(s, str) and len(s) >= 4}, key=len, reverse=True)
        self.numbers: dict[str, int] = {}
        self.given: dict[tuple[str, str], str] = {}
        self.user = (user or "").strip()
        self.computer = (computer or "").strip()
        self.tree: dict[str, dict] = {}
        self.basenames: set[str] = set()       # known file names, to catch one mentioned without its folder
        for p in known_paths:
            self._add_path(p)
        self.names = self._dictionary(names, "title")
        self.hosts = self._dictionary(hosts, "server") + self._dictionary(sites, "site")
        self.drives = self._dictionary(drives, "drive id", digits=8, before="(?:0x)?")

    # --- placeholders ------------------------------------------------------------------------------------------
    def token(self, kind: str, value: str) -> str:
        key = (kind, value.lower())
        if key not in self.given:
            self.numbers[kind] = self.numbers.get(kind, 0) + 1
            self.given[key] = f"<{kind} {self.numbers[kind]}>"
        return self.given[key]

    def _component(self, name: str, last: bool) -> str:
        low = name.lower()
        if low in _KEEP or low in _KEEP_FILES or _SEASON.match(name):
            return name
        if self.user and low == self.user.lower():
            return "<user>"
        m = _EXT_RE.search(name)
        if last and m and m.end() == len(name):
            return self.token("file", name[:m.start()]) + name[m.start():]
        return self.token("file" if last and m else "folder", name)

    def _dictionary(self, values, kind: str, digits: int = 0, before: str = "") -> list[tuple[re.Pattern, str]]:
        """What to look for, and its placeholder. digits: a value of digits only counts from this many on (0: never);
        before: what can stand in front of it."""
        out = []
        for v in sorted({v.strip() for v in values if isinstance(v, str)}, key=len, reverse=True):
            if len(v) < 2 or v.isdigit() and not 0 < digits <= len(v) or v.lower() in _KEEP or \
                    v.lower() in ("sonarr", "radarr", "plex", "jellyfin", "emby"):
                continue
            out.append((re.compile(r"(?<![\w])%s%s(?![\w])" % (before, re.escape(v)), re.I), self.token(kind, v)))
        return out

    # --- known paths -------------------------------------------------------------------------------------------
    def _add_path(self, p: str) -> None:
        if not isinstance(p, str) or not p.strip():
            return
        p = p.strip()
        if p.startswith("/"):
            root, parts = "/", [c for c in p.split("/") if c]
        else:
            drive, rest = ntpath.splitdrive(p)
            if not drive:
                return
            root, parts = drive.lower(), [c for c in re.split(r"[\\/]", rest) if c]
        node = self.tree.setdefault(root, {})
        for c in parts:
            node = node.setdefault(c.lower(), {})
        if parts and _EXT_RE.search(parts[-1]):
            self.basenames.add(parts[-1].lower())

    def _walk(self, line: str, pos: int, node: dict | None, sep: str, out: list[str]) -> int:
        """From pos (at a separator), replace path components until the path ends; returns where it ended."""
        while pos < len(line) and line[pos] == sep:
            end = pos + 1
            while end < len(line) and line[end] not in _ILLEGAL and not (sep == "/" and line[end] in "\"'"):
                end += 1
            rest = line[pos + 1:end]
            low = rest.lower()
            best = ""
            for name in (node or {}):
                if len(name) > len(best) and low.startswith(name) and \
                        (len(rest) == len(name) or not rest[len(name)].isalnum()):
                    best = name
            if best:
                nxt = rest[len(best):len(best) + 1]
                out.append(sep + self._component(rest[:len(best)], last=nxt != sep))
                pos += 1 + len(best)
                node = node[best]
                continue
            # not a path FrameMedic knows: every component up to where the path must end is replaced
            parts = rest.split(sep)
            for i, part in enumerate(parts):
                if not part:
                    out.append(sep)
                    continue
                if i < len(parts) - 1:
                    out.append(sep + self._component(part, last=False))
                    continue
                m = None
                for m in _EXT_RE.finditer(part):       # the last known file type ends the name; the rest is the message
                    pass
                if m and m.end() < len(part):
                    out.append(sep + self._component(part[:m.end()], last=True))
                    out.append(part[m.end():])
                else:
                    out.append(sep + self._component(part.rstrip(), last=True) + part[len(part.rstrip()):])
            return end
        return pos

    def _paths(self, line: str) -> str:
        out, pos = [], 0
        for m in _WIN_START.finditer(line):
            if m.start() < pos:
                continue
            out.append(line[pos:m.start()])
            if m.group(1):
                root = m.group(1)
                out.append(root.upper())
                node = self.tree.get(root.lower())
            else:
                unc = (m.group(2) or m.group(3)).replace("/", "\\")
                server, _, share = unc[2:].partition("\\")
                out.append("\\\\" + self.token("server", server) + ("\\" + self._component(share, False) if share
                                                                     else ""))
                node = self.tree.get(unc.lower())
            sep = line[m.end():m.end() + 1] if line[m.end():m.end() + 1] in ("\\", "/") else "\\"
            pos = self._walk(line, m.end(), node, sep, out)
        out.append(line[pos:])
        line = "".join(out)
        out, pos = [], 0
        for m in _POSIX_START.finditer(line):
            if m.start() < pos:
                continue
            out.append(line[pos:m.start()])
            pos = self._walk(line, m.start(), self.tree.get("/"), "/", out)
        out.append(line[pos:])
        return "".join(out)

    # --- text --------------------------------------------------------------------------------------------------
    def secrets_only(self, text: str) -> str:
        from .clients import scrub_credentials
        for s in self.secrets:
            text = re.sub(re.escape(s), "***", text, flags=re.I)
        text = _SECRET_PARAM.sub(lambda m: m.group(1) + m.group(2) + "***", scrub_credentials(text))
        return _HEX32.sub("***", text)

    def _url(self, m: re.Match) -> str:
        try:
            u = urlsplit(m.group(0))
            host = u.hostname or ""
            port = f":{u.port}" if u.port else ""
        except ValueError:
            return "<server>"
        return f"{u.scheme}://{self.token('server', host) if host else '<server>'}"

    def _ip(self, m: re.Match) -> str:
        v = m.group(0)
        if all(int(x) <= 255 for x in v.split(".")):
            return self.token("ip", v)
        return v

    def _ip6(self, m: re.Match) -> str:
        v = m.group(0)
        if "::" in v or v.count(":") >= 5:
            return self.token("ip", v)
        return v

    def _bare_files(self, t: str) -> str:
        """A known file name mentioned without its folder (as in some ffmpeg messages)."""
        if not self.basenames:
            return t
        out, pos = [], 0
        for m in _EXT_RE.finditer(t):
            if m.start() < pos:
                continue
            best = -1
            for start in range(max(pos, m.start() - 255), m.start()):
                if (start == 0 or t[start - 1] in " '\"([/=") and t[start:m.end()].lower() in self.basenames:
                    best = start
                    break                          # the earliest start is the longest name
            if best >= 0:
                out.append(t[pos:best])
                name = t[best:m.end()]
                out.append(self.token("file", name[:m.start() - best]) + name[m.start() - best:])
                pos = m.end()
        out.append(t[pos:])
        return "".join(out)

    def _outside(self, text: str, fn) -> str:
        """fn applied to the text between placeholders (never inside one)."""
        out, pos = [], 0
        for m in _PLACEHOLDER.finditer(text):
            out.append(fn(text[pos:m.start()]))
            out.append(m.group(0))
            pos = m.end()
        out.append(fn(text[pos:]))
        return "".join(out)

    def line(self, line: str) -> str:
        line = self.secrets_only(line)
        line = _URL.sub(self._url, line)
        line = self._paths(line)

        def rest(t: str) -> str:
            t = self._bare_files(t)
            t = _EMAIL.sub("<email>", t)
            t = _IPV4.sub(self._ip, t)
            t = _IPV6.sub(self._ip6, t)
            for rx, tok in self.drives + self.hosts + self.names:
                t = rx.sub(tok, t)
            for value, tok in ((self.user, "<user>"), (self.computer, "<computer>")):
                if len(value) >= 3:
                    t = re.sub(r"(?<![\w])%s(?![\w])" % re.escape(value), tok, t, flags=re.I)
            return t
        return self._outside(line, rest)

    def text(self, text: str) -> str:
        return "\n".join(self.line(x) for x in text.split("\n"))

    def value(self, v):
        """A settings value with every string de-identified (and anything key-like removed)."""
        if isinstance(v, dict):
            return {k: ("***" if re.search(r"(?i)key|token|password|secret", str(k)) and isinstance(x, str) and x
                        else self.value(x)) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x) for x in v]
        if isinstance(v, str):
            return self.line(v)
        return v


# --- what goes in --------------------------------------------------------------------------------------------------
def _read_db(path: str):
    if not os.path.exists(path):
        return None
    con = sqlite3.connect(f"file:{path.replace(os.sep, '/')}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _settings_paths(s: dict) -> tuple[list[str], list[str], list[str], list[str]]:
    """(paths, names, hosts, sites) the settings mention."""
    found_paths, names, hosts, sites = [], [], [], []
    for f in s.get("folders") or []:
        found_paths.append((f or {}).get("path", ""))
    for c in s.get("connections") or []:
        names.append(c.get("name", ""))
        hosts.append(urlsplit(c.get("url") or "").hostname or "")
        for lib in c.get("libraries") or []:
            found_paths += [lib.get("path", ""), lib.get("local", "")]
    for k in ("plex", "jellyfin", "emby"):
        m = s.get(k) or {}
        hosts.append(urlsplit(m.get("url") or "").hostname or "")
        for lib in m.get("libraries") or []:
            if isinstance(lib, dict):
                found_paths += [lib.get("path", ""), lib.get("local", "")]
    found_paths.append((s.get("replace") or {}).get("quarantine_folder", ""))
    for site in (s.get("report") or {}).get("my_sites") or []:
        if isinstance(site, str):
            sites.append(urlsplit(site if "://" in site else "https://" + site).hostname or site)
    for t in (s.get("tools") or {}).values():
        if isinstance(t, str):
            found_paths.append(t)
    return [p for p in found_paths if p], [n for n in names if n], [h for h in hosts if h], sites


class ExportError(RuntimeError):
    pass


def _secrets(s: dict) -> list[str]:
    """Every saved key, to remove from the export. If they can't be read, nothing is exported (it couldn't be
    sure they're all removed)."""
    from . import credstore
    out = []
    try:
        from .clients import url_secrets
        for name, _label, url in credstore.export_names(s):
            out += credstore.every_key_strict(name)   # one strict read each: a failed read stops the export
            out += url_secrets(url)                   # and the sign-in parts of its saved address
        for c in s.get("connections") or []:
            out += url_secrets(c.get("url", "") if isinstance(c, dict) else "")
    except Exception as e:                       # noqa: BLE001
        raise ExportError(f"the saved keys couldn't be read ({type(e).__name__}), so nothing was exported") from None
    return [x for x in out if x]


def _drive_ids(con) -> list[str]:
    """Every serial and id saved for a drive: as it was read, without its separators, and in fours as Windows writes
    an NVMe drive's."""
    from . import drives, smart
    out: set[str] = set()
    try:
        out |= {str(r[0]) for r in con.execute("SELECT DISTINCT serial FROM drive_health") if r[0]}
        out |= smart.ids(con)
    except sqlite3.Error:
        pass
    out |= {drives.norm(x) for x in out} | {x.strip().rstrip(".") for x in out}
    out |= {"_".join(x[i:i + 4] for i in range(0, len(x), 4)) for x in out if re.fullmatch(r"[0-9A-Fa-f]{16,32}", x)}
    return [x for x in out if x]


def deidentifier_for(s: dict, con=None) -> Deidentifier:
    found_paths, names, hosts, sites = _settings_paths(s)
    drives: list[str] = []
    if con is not None:
        for sql in ("SELECT path FROM files", "SELECT path FROM actions", "SELECT new_path FROM actions",
                    "SELECT quarantine_path FROM actions", "SELECT path FROM junk", "SELECT label FROM actions"):
            try:
                rows = [r[0] for r in con.execute(sql) if r[0]]
            except sqlite3.Error:
                continue
            (names if "label" in sql else found_paths).extend(rows)
        drives = _drive_ids(con)
    found_paths += [paths.home(), os.path.expanduser("~")]
    return Deidentifier(found_paths, names, hosts, sites, _secrets(s), user=os.environ.get("USERNAME", ""),
                        computer=os.environ.get("COMPUTERNAME", ""), drives=drives)


# the values the summary shows as they are; anything else (an imported database can hold any text) is "other"
_VERDICTS = {"ok", "suspect", "corrupt", "pending", "error", "ignored", "drm", "not checked", "unreadable"}
_STATUSES = {"pending", "in_progress", "replaced", "verified", "superseded", "purged", "restored", "rolled_back",
             "resolved", "needs_attention", "failed", "held"}
_RUN_MODES = {"replace", "report", "quick", "deep", "full", "checksums", "sample", "newfiles"}
_RUN_STATUSES = {"", "running", "completed", "stopped", "interrupted", "paused", "failed"}
_DRIVE_KINDS = {"ok", "basic", "warning", "failing", "missing", "unknown"}


def _counted(con, sql: str, allowed: set) -> list[tuple[str, int]]:
    out: dict[str, int] = {}
    for v, n in con.execute(sql):
        k = v if v in allowed else "other"
        out[k] = out.get(k, 0) + n
    return sorted(out.items())


def _drive_findings(r: dict) -> str:
    """What was found on a drive, by the names this version gives it: never what the drive itself wrote."""
    out = [f"{k} {f['level']}" + (f" {f['n']}" if f.get("n") is not None else "")
           for k, f in sorted(r["state"]["findings"].items()) if re.fullmatch(r"(smartctl|windows):[a-z]+[0-9]{0,3}", k)]
    return f" ({', '.join(out)})" if out else ""


def _summary(s: dict, con, d: Deidentifier, deidentified: bool) -> str:
    from . import proc, smart, updater
    show = d.line if deidentified else d.secrets_only
    lines = [f"FrameMedic {__version__}",
             f"Exported: {datetime.datetime.now():%Y-%m-%d %H:%M}",
             f"Kind: {'de-identified' if deidentified else 'complete'} (API keys and tokens removed)",
             f"Install: {updater.install_mode() or 'from source'}",
             f"Windows: {platform.platform()}", ""]
    try:
        report = proc.tool_report(s.get("tools") or {}, check_versions=False)   # nothing is run
        lines.append("Tools:")
        for n, r in report.items():
            lines.append(show(f"  {n}: {r['source']}; {r['version'] or 'no version'}; {r['path'] or '-'}"
                              + (f"; problem: {r['custom_problem']}" if r.get("custom_problem") else "")))
        lines.append("")
    except Exception as e:                     # the summary is a help, never a reason to fail
        lines.append(f"Tools: couldn't be checked ({type(e).__name__})\n")
    if con is not None:
        try:
            lines.append(f"Files: {con.execute('SELECT COUNT(*) FROM files').fetchone()[0]}")
            for v, n in _counted(con, "SELECT COALESCE(verdict,'not checked'), COUNT(*) FROM files GROUP BY 1",
                                 _VERDICTS):
                lines.append(f"  {v}: {n}")
            lines.append("Replacements:")
            for st, n in _counted(con, "SELECT status, COUNT(*) FROM actions GROUP BY status", _STATUSES):
                lines.append(f"  {st}: {n}")
            lines.append(f"Database version: {con.execute('PRAGMA user_version').fetchone()[0]}")
            lines.append("Last runs:")
            for r in con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 10"):   # (kind: 0.4.0 on)
                mode = r["mode"] if r["mode"] in _RUN_MODES else "other"
                if "kind" in r.keys() and r["kind"] == "new":
                    mode = "new downloads"
                status = (r["status"] or "") if (r["status"] or "") in _RUN_STATUSES else "other"
                try:
                    st = json.loads(r["stats"] or "{}")
                except ValueError:
                    st = {}
                nums = ", ".join(f"{k} {v}" for k, v in st.items() if isinstance(v, (int, float))
                                 and not isinstance(v, bool))
                took = f"{((r['ended'] or r['started']) - r['started']) / 60:.0f} min" if r["started"] else "?"
                started = datetime.datetime.fromtimestamp(r["started"]).strftime(
                    "%Y-%m-%d" if deidentified else "%Y-%m-%d %H:%M") if r["started"] else "?"
                lines.append(show(f"  {started}  {mode}  {status}  {took}  {nums}"))
            lines.append("Drives:")
            for r in smart.latest(con):
                status = r["kind"] if r["kind"] in _DRIVE_KINDS else "other"
                model = "" if deidentified else f"{r['model'] or '?'}: "
                lines.append(show(f"  {r['disk']}: {model}{status}{_drive_findings(r)}"))
        except sqlite3.Error as e:
            lines.append(f"Database: couldn't be read ({e})")
    return "\n".join(lines) + "\n"


README = """FrameMedic logs, exported {when} from FrameMedic {version}.

{kind}

Inside:
  summary.txt     version, Windows, tools, counts and the last runs
  settings.json   the settings that help to diagnose a problem (no addresses, folders or names)
  logs/           FrameMedic's activity log (the last 30 days, written by this version and later){deletions}

API keys and tokens were removed from everything. Nothing was sent anywhere: share this file only if you
want to, for example by attaching it to a GitHub issue.
"""

KIND_TEXT = {
    True: ("De-identified: file and folder names, server addresses and names, connection, site and media titles,\n"
           "your Windows user and computer names, email addresses and IP addresses were replaced by placeholders\n"
           "such as <folder 3> or <server 1> (the same thing always has the same placeholder). Drive letters,\n"
           "file types, FrameMedic's messages, versions and settings values were kept. Have a look before you\n"
           "share it: a name FrameMedic didn't recognise could still be there."),
    False: ("Complete: the logs as written, including the names of your files and folders and your server\n"
            "addresses. Share it only with someone you trust; for a public place, export a de-identified copy."),
}


def free_path(folder: str, deidentified: bool, now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now()
    base = f"FrameMedic-logs-{now:%Y-%m-%d-%H%M}-{'deidentified' if deidentified else 'complete'}"
    return os.path.join(folder, base + ".zip")


def export(folder: str | None = None, deidentified: bool = True) -> str:
    """Write the zip into folder (your Downloads folder unless given), under a name nothing has yet, and
    return its path. Never replaces a file."""
    from . import settings as settings_mod
    folder = folder or os.path.join(os.path.expanduser("~"), "Downloads")
    os.makedirs(folder, exist_ok=True)
    s = settings_mod.load()
    con = None
    try:
        con = _read_db(paths.db_file())
    except sqlite3.Error:
        con = None
    try:
        d = deidentifier_for(s, con)
        clean = d.text if deidentified else d.secrets_only
        logs = []
        log_dir = paths.log_dir()
        for n in sorted(os.listdir(log_dir)) if os.path.isdir(log_dir) else []:
            p = os.path.join(log_dir, n)
            # only this version's own log (activity.log): an earlier version's could hold a server's text
            # this version's own activity log only: the deletion log can hold lines an earlier version wrote
            # (with a server's text in them), so it stays on this PC
            if n.startswith("activity.log") and os.path.isfile(p):
                with open(p, encoding="utf-8", errors="replace") as f:
                    logs.append((n, clean(_last_days(f.read(), 30))))
        # the same short list in both kinds, screened like everything else in the zip (a value typed in could
        # still hold part of a saved key)
        settings_text = d.secrets_only(json.dumps(diagnostic_settings(s), indent=1))
        summary = _summary(s, con, d, deidentified)
    finally:
        if con is not None:
            con.close()
    readme = README.format(when=f"{datetime.datetime.now():%Y-%m-%d %H:%M}", version=__version__,
                           kind=KIND_TEXT[deidentified],
                           settings_note=" (de-identified)" if deidentified else "",
                           deletions="")
    # written to a file of its own first (a new, unique name in the same folder), then given its final name in one
    # step that never replaces a file; if anything fails, only that file of its own is removed
    import tempfile as _tempfile
    private = _tempfile.mkdtemp(prefix=".FrameMedic-logs-", dir=folder)    # a new folder of its own
    staging = os.path.join(private, "export.zip")
    created = False
    try:
        with open(staging, "xb") as fh:
            created = True                     # its own file from here on (removed if anything below fails)
            with zipfile.ZipFile(fh, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("README.txt", readme)
                z.writestr("summary.txt", summary)
                z.writestr("settings.json", settings_text)
                for n_, body in logs:
                    z.writestr(f"logs/{n_}", body)
        base = free_path(folder, deidentified)
        stem, ext = os.path.splitext(base)
        for n in range(1, 1000):
            path = base if n == 1 else f"{stem} ({n}){ext}"
            try:
                os.rename(staging, path)       # fails rather than replace a file that's there
                return path
            except FileExistsError:
                continue
        raise ExportError("no free file name in that folder")
    except BaseException:
        if created:
            try:
                os.remove(staging)             # only the file it created, in its own folder
            except OSError:
                pass
        raise
    finally:
        try:
            os.rmdir(private)                  # its own folder, only if empty
        except OSError:
            pass



_NUM = (int, float)


def diagnostic_settings(s: dict) -> dict:
    """The settings that help to diagnose a problem, and nothing else: numbers, switches and choices from
    FrameMedic's own lists. Addresses, folders, names, connection IDs, your own patterns and anything typed in
    are left out (only whether they're set, or how many there are)."""
    def pick(sec: dict, fields: dict) -> dict:
        out = {}
        for k, kind in fields.items():
            v = (sec or {}).get(k)
            if kind == "bool":
                out[k] = v if isinstance(v, bool) else None
            elif kind == "num":
                out[k] = v if isinstance(v, _NUM) and not isinstance(v, bool) else None
            elif kind == "time":
                out[k] = v if isinstance(v, str) and re.fullmatch(r"\d{1,2}:\d{2}", v) else None
            elif kind == "set":
                out[k] = "set" if v else "not set"
            elif kind == "count":
                out[k] = len(v) if isinstance(v, (list, dict)) else 0
            elif isinstance(kind, (set, frozenset)):
                out[k] = v if v in kind else ("other" if v else v)
        return out
    known_ext = r"\.[a-z0-9!]{1,10}"
    checks = s.get("checks") or {}
    th = s.get("thresholds") or {}
    from .settings import DEFAULT_IGNORE_PATTERNS
    builtin = {p.lower() for p in DEFAULT_IGNORE_PATTERNS}
    pats = [p for p in th.get("ignore_patterns") or [] if isinstance(p, str)]
    return {
        "mode": s.get("mode") if s.get("mode") in ("report", "replace") else "other",
        "connections": [{"kind": c.get("kind") if c.get("kind") in ("sonarr", "radarr") else "other",
                         **pick(c, {"enabled": "bool", "connected": "bool", "url": "set", "libraries": "count"})}
                        for c in s.get("connections") or [] if isinstance(c, dict)],
        "folders": len(s.get("folders") or []),
        **{srv: pick(s.get(srv), {"enabled": "bool", "url": "set", "flag_unanalysed": "bool", "paths": "count"})
           for srv in ("plex", "jellyfin", "emby")},
        "report": {"my_sites": len((s.get("report") or {}).get("my_sites") or [])},
        **{srv: pick(s.get(srv), {"enabled": "bool", "url": "set"}) for srv in ("sabnzbd", "bazarr")},
        "tdarr": pick(s.get("tdarr"), {"enabled": "bool", "url": "set", "paths": "count"}),
        "notify": pick(s.get("notify"), {"ntfy_on": "bool", "ntfy_server": "set", "discord_on": "bool",
                                         "on_corrupt": "bool", "on_attention": "bool", "on_brake": "bool",
                                         "on_drive": "bool"}),
        "arr": pick(s.get("arr"), {"restore_monitoring": "bool", "blocklist_first": "bool", "health_gate": "bool",
                                   "queue_progress": "bool", "new_imports_minutes": "num", "tag_broken": "bool"}),
        "schedule": pick(s.get("schedule"), {"enabled": "bool", "start_at": "time", "end_at": "time",
                                              "grace_minutes": "num", "workers": "num",
                                              "priority": {"idle", "below_normal", "normal"},
                                              "pause_while_plex_transcoding": "bool", "run_when_logged_off": "bool"}),
        "checks": {**pick(checks, {"min_file_age_minutes": "num", "new_file_days": "num", "deep_segments": "num",
                                   "deep_segments_new": "num", "segment_seconds": "num", "tail_offset_seconds": "num",
                                   "decode_threads": "num", "hwaccel": {"", "none", "auto", "d3d11va", "dxva2",
                                                                        "cuda", "qsv", "vulkan"},
                                   "hwaccel_device": "set", "hwaccel_min_height": "num", "hw_segment_timeout": "num",
                                   "segment_timeout": "num", "zero_blocks_sampled": "num",
                                   "follow_renames": "bool", "recheck_moved": "bool", "recheck_moved_days": "num"}),
                   "extensions": [x for x in checks.get("extensions") or []
                                  if isinstance(x, str) and re.fullmatch(known_ext, x)],
                   "skip_name_contains": len(checks.get("skip_name_contains") or []),
                   "deep_order": [x for x in checks.get("deep_order") or []
                                  if isinstance(x, str) and re.fullmatch(r"[a-z_]{1,30}", x)]},
        "content": pick(s.get("content"), {"detect_black": "bool", "detect_frozen": "bool", "detect_silence": "bool",
                                           "share": "num"}),
        "fingerprint": pick(s.get("fingerprint"), {"enabled": "bool", "verify_days": "num",
                                                   "changed_verdict": {"suspect", "corrupt", "ok"}}),
        "runtime": pick(s.get("runtime"), {"enabled": "bool", "suspect_below": "num", "corrupt_below": "num"}),
        "junk": {**pick(s.get("junk"), {"enabled": "bool"}),
                 **{k: [x for x in (s.get("junk") or {}).get(k) or [] if isinstance(x, str) and re.fullmatch(known_ext, x)]
                    for k in ("dangerous", "leftover")}},
        "thresholds": {**pick(th, {"min_duration_seconds": "num", "deep_errors_corrupt": "num",
                                   "deep_errors_suspect": "num", "min_frame_ratio": "num", "require_audio": "bool",
                                   "audio_errors_forgiven_per_segment": "num"}),
                       "ignore_patterns": {"built in": sum(p.lower() in builtin for p in pats),
                                           "your own": sum(p.lower() not in builtin for p in pats)}},
        "replace": pick(s.get("replace"), {"max_per_run": "num", "max_per_day": "num", "brake_enabled": "bool",
                                           "abort_if_new_corrupt_over": "num", "brake_same_message_files": "num",
                                           "min_age_hours": "num", "max_strikes": "num",
                                           "replacement_timeout_hours": "num", "quarantine_days": "num",
                                           "quarantine_location": {"drive", "folder"}, "quarantine_folder": "set",
                                           "without_arr": {"report", "quarantine"}}),
        "recheck": pick(s.get("recheck"), {"ok_days": "num", "suspect_days": "num"}),
        "smart": pick(s.get("smart"), {"enabled": "bool", "pause_replacements_if_failing": "bool"}),
        "updates": pick(s.get("updates"), {"check_on_start": "bool", "check_every_hours": "num",
                                           "auto_install": "bool", "include_betas": "bool"}),
        "ui": pick(s.get("ui"), {"theme": {"system", "light", "dark"}, "close_to_tray": "bool"}),
    }


def _last_days(text: str, days: int) -> str:
    """Only the log entries from the last `days` days (a line without its own date belongs to the entry above)."""
    cut = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    out, keep = [], False
    for line in text.splitlines():
        if re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", line):
            keep = line[:19] >= cut
        if keep:
            out.append(line)
    return "\n".join(out) + ("\n" if out else "")


def _keys_removed(v):
    if isinstance(v, dict):
        return {k: ("***" if re.search(r"(?i)key|token|password|secret", str(k)) and isinstance(x, str) and x
                    else _keys_removed(x)) for k, x in v.items()}
    if isinstance(v, list):
        return [_keys_removed(x) for x in v]
    return v

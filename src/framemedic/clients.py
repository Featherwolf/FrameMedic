"""Small HTTP clients for Sonarr / Radarr (API v3), Plex, Jellyfin and Emby. Keys only ever go in headers."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from .util import key_of


class ApiError(RuntimeError):
    """status: the HTTP status the server answered with (it definitely received the request), or None
    when no answer came back (it may or may not have acted)."""

    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to the same scheme, host and port: an API key must never be sent elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        a, b = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (a.scheme, a.hostname, a.port) != (b.scheme, b.hostname, b.port):
            raise ApiError(f"the server redirected to another address ({b.scheme}://{b.hostname}); "
                           "check the URL in Connections", code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SameOriginRedirects)


def _redact(text: str, headers: dict) -> str:
    """Remove every header value, and every quoted value inside one (Jellyfin's Token="..."), from text."""
    import re as _re
    for v in headers.values():
        if not isinstance(v, str):
            continue
        for part in [v] + _re.findall(r'"([^"]{4,})"', v):
            if len(part) >= 4:
                text = text.replace(part, "***")
    return text


def http_json(method: str, url: str, headers: dict, body=None, timeout: float = 60):
    data = None
    h = {"Accept": "application/json", **headers}
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    where = f"{method} {urllib.parse.urlsplit(url).path}"
    try:
        with _opener.open(req, timeout=timeout) as r:
            raw = r.read()
    except ApiError:
        raise
    except urllib.error.HTTPError as e:
        # redact the whole answer first, then shorten it (a key cut in half couldn't be found)
        detail = _redact(e.read(65536).decode("utf-8", "replace"), headers)[:300]
        raise ApiError(f"{where} -> HTTP {e.code}: {detail}", e.code) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        reason = _redact(str(getattr(e, "reason", e)), headers)
        raise ApiError(f"{where} -> {reason}") from None
    if not raw:
        return None
    return json.loads(raw)


_SECRET_PARAM = re.compile(r"^(r|i)$|api|key|token|pass|auth|sig|secret|sess|rss|uid|user|login|cookie", re.I)
# (newznab feeds put the user's id and API key in "i" and "r")


def release_page_url(url) -> str | None:
    """A release's page link from Sonarr/Radarr history, made safe to open: http(s) only, no user name or
    password, no key-like query values, and never an API or download link (those carry the indexer key)."""
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        u = urllib.parse.urlsplit(url.strip())
        port = u.port
    except ValueError:
        return None
    host = u.hostname or ""
    if u.scheme.lower() not in ("http", "https") or not host:
        return None
    path = u.path.rstrip("/").lower()
    q = [(k, v) for k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=True) if not _SECRET_PARAM.search(k)]
    if path.endswith(("/api", "/download", ".nzb", ".torrent")) or "/api/" in path + "/" or \
            any(k.lower() == "t" for k, _ in q):
        return None
    if ":" in host:
        host = f"[{host}]"
    if port:
        host += f":{port}"
    return urllib.parse.urlunsplit((u.scheme.lower(), host, u.path, urllib.parse.urlencode(q), ""))


class Arr:
    """Sonarr / Radarr client. `maps` translate between the app's paths and this PC's paths."""

    def __init__(self, kind: str, url: str, key: str, maps: list[tuple[str, str]] | None = None,
                 name: str = "", conn_id: str = ""):
        self.kind, self.url, self._key = kind, url.rstrip("/"), key
        self.name, self.id = name or kind.capitalize(), conn_id or kind
        self.maps = [(key_of(r), key_of(l), l) for r, l in (maps or [])]
        self._series = None
        self._movies = None
        self._queue = None
        self._epfiles: dict[int, list] = {}

    # ---- path translation
    def to_local(self, p: str) -> str:
        if not p:
            return p
        k = key_of(p)
        for rk, lk, l in self.maps:
            if k == rk or k.startswith(rk + os.sep) or k.startswith(rk + "/"):
                rest = p[len(rk):].lstrip("\\/")
                return os.path.join(l, rest.replace("/", os.sep))
        return p

    def call(self, method, path, body=None, _timeout: float = 60, **params):
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        return http_json(method, f"{self.url}/api/v3{path}{q}", {"X-Api-Key": self._key}, body, timeout=_timeout)

    # ---- connection test / discovery
    def status(self, timeout: float = 60) -> dict:
        return self.call("GET", "/system/status", _timeout=timeout)

    def root_folders(self) -> list[dict]:
        return self.call("GET", "/rootfolder")

    def media_management(self) -> dict:
        return self.call("GET", "/config/mediamanagement")

    # ---- lookups
    def series(self):
        if self._series is None:
            self._series = self.call("GET", "/series")
        return self._series

    def movies(self):
        if self._movies is None:
            self._movies = self.call("GET", "/movie")
        return self._movies

    def queued_ids(self) -> set[int]:
        """episodeIds (sonarr) or movieIds (radarr) with something in the download queue."""
        if self._queue is None:
            recs, page = [], 1
            while True:
                r = self.call("GET", "/queue", page=page, pageSize=500)
                recs += r.get("records", [])
                if page * 500 >= r.get("totalRecords", 0):
                    break
                page += 1
            field = "episodeId" if self.kind == "sonarr" else "movieId"
            self._queue = {x[field] for x in recs if x.get(field)}
        return self._queue

    def file_record(self, file_id: int) -> dict | None:
        """The episode/movie file record by id, or None if it no longer exists (raises ApiError otherwise)."""
        try:
            return self.call("GET", f"/{'episodefile' if self.kind == 'sonarr' else 'moviefile'}/{int(file_id)}")
        except ApiError as e:
            if e.status == 404:
                return None
            raise

    def match(self, path: str) -> dict | None:
        """The Sonarr episode file / Radarr movie file at local `path`, or None."""
        k = key_of(path)
        if self.kind == "sonarr":
            matches = [s for s in self.series() if k.startswith(key_of(self.to_local(s["path"])) + os.sep)]
            if not matches:
                return None
            deepest = max(len(key_of(self.to_local(s["path"]))) for s in matches)
            best_all = [s for s in matches if len(key_of(self.to_local(s["path"]))) == deepest]
            if len(best_all) > 1:             # two series in the same folder: can't tell which
                return {"ambiguous": True, "label": best_all[0]["title"]}
            best = best_all[0]
            sid = best["id"]
            if sid not in self._epfiles:
                self._epfiles[sid] = self.call("GET", "/episodefile", seriesId=sid)
            found = [f for f in self._epfiles[sid] if key_of(self.to_local(f.get("path", ""))) == k]
            if len(found) > 1:
                return {"ambiguous": True, "label": best["title"]}
            ef = found[0] if found else None
            if not ef:
                return None
            eps = [e for e in self.call("GET", "/episode", seriesId=sid) if e.get("episodeFileId") == ef["id"]]
            label = best["title"] + " " + ", ".join(
                f"S{e['seasonNumber']:02d}E{e['episodeNumber']:02d}" for e in eps)
            return {"parent_id": sid, "file_id": ef["id"], "item_ids": [e["id"] for e in eps],
                    "monitored": all(e.get("monitored") for e in eps), "label": label, "size": ef.get("size"),
                    "remote_path": ef.get("path")}
        found = []
        for m in self.movies():
            mf = m.get("movieFile") or {}
            p = mf.get("path") or (os.path.join(m["path"], mf["relativePath"]) if mf.get("relativePath") else "")
            if p and key_of(self.to_local(p)) == k:
                found.append({"parent_id": m["id"], "file_id": mf["id"], "item_ids": [m["id"]],
                              "monitored": bool(m.get("monitored")), "label": f"{m['title']} ({m.get('year')})",
                              "size": mf.get("size"), "remote_path": p})
        if len(found) > 1:
            return {"ambiguous": True, "label": found[0]["label"]}
        return found[0] if found else None

    # ---- actions
    def delete_file(self, file_id: int):
        self.call("DELETE", f"/{'episodefile' if self.kind == 'sonarr' else 'moviefile'}/{file_id}")

    def ensure_monitored(self, item_ids: list[int]):
        if self.kind == "sonarr":
            self.call("PUT", "/episode/monitor", {"episodeIds": item_ids, "monitored": True})
        else:
            self.call("PUT", "/movie/editor", {"movieIds": item_ids, "monitored": True})

    def search(self, item_ids: list[int]):
        if self.kind == "sonarr":
            self.call("POST", "/command", {"name": "EpisodeSearch", "episodeIds": item_ids})
        else:
            self.call("POST", "/command", {"name": "MoviesSearch", "movieIds": item_ids})

    def rescan(self, parent_id: int):
        if self.kind == "sonarr":
            self.call("POST", "/command", {"name": "RescanSeries", "seriesId": parent_id})
        else:
            self.call("POST", "/command", {"name": "RescanMovie", "movieIds": [parent_id]})

    def current_file(self, parent_id: int, item_ids: list[int]) -> str | None:
        """Local path of the file now attached to the item(s), or None."""
        if self.kind == "sonarr":
            eps = [self.call("GET", f"/episode/{i}") for i in item_ids]
            if not eps or any(not ep.get("hasFile") or not ep.get("episodeFileId") for ep in eps):
                return None                   # arrived only when every episode the old file held has a file
            return self.to_local(self.call("GET", f"/episodefile/{eps[0]['episodeFileId']}").get("path"))
        m = self.call("GET", f"/movie/{parent_id}")
        if not m.get("hasFile"):
            return None
        mf = m.get("movieFile") or {}
        return self.to_local(mf.get("path") or os.path.join(m["path"], mf.get("relativePath", "")))

    def blocklist_release_of(self, path: str, parent_id: int, item_ids: list[int]) -> str:
        """Mark the download that produced local `path` as failed, which blocklists it."""
        grab = self.find_grab(path, parent_id, item_ids)
        return self.mark_failed(grab) if isinstance(grab, dict) else grab

    def mark_failed(self, grab: dict) -> str:
        self.call("POST", f"/history/failed/{grab['id']}")
        return f"blocklisted release: {grab.get('sourceTitle', '?')}"

    def find_grab(self, path: str, parent_id: int, item_ids: list[int]) -> dict | str:
        """The history record of the download that produced local `path` (looked up while the file is still
        there), or a message saying why it couldn't be identified."""
        k = key_of(path)
        if self.kind == "sonarr":
            hist = self.call("GET", "/history/series", seriesId=parent_id, episodeId=item_ids[0])
        else:
            hist = self.call("GET", "/history/movie", movieId=parent_id)
        hist = hist if isinstance(hist, list) else hist.get("records", [])
        imp = next((h for h in hist if h.get("eventType") == "downloadFolderImported"
                    and key_of(self.to_local((h.get("data") or {}).get("importedPath", "") or "")) == k), None)
        if not imp or not imp.get("downloadId"):
            return "could not find the download history for this file, so nothing was blocklisted"
        grab = next((h for h in hist if h.get("eventType") == "grabbed"
                     and h.get("downloadId") == imp["downloadId"]), None)
        if not grab:
            return "found the import but not the matching grab, so nothing was blocklisted"
        return grab

    def release_of(self, path: str, parent_id: int, item_ids: list[int]) -> dict | str:
        """The release that produced local `path`, from the download history: {title, indexer, url}. url is
        the release's page (made safe by release_page_url) or None. The download link is never read: it
        carries the indexer's API key. Read-only."""
        grab = self.find_grab(path, parent_id, item_ids)
        if isinstance(grab, str):
            return (f"{self.name} has no download record for this file (its history may have been cleaned up, "
                    "or the file was imported by hand), so FrameMedic can't tell where it came from.")
        data = grab.get("data") or {}
        return {"title": str(grab.get("sourceTitle") or ""), "indexer": str(data.get("indexer") or ""),
                "url": release_page_url(data.get("nzbInfoUrl") or data.get("infoUrl"))}


class Plex:
    def __init__(self, url: str, token: str):
        self.url, self._tok = url.rstrip("/"), token

    def get(self, path, start=None, size=None, timeout: float = 120):
        h = {"X-Plex-Token": self._tok}
        if start is not None:
            h["X-Plex-Container-Start"], h["X-Plex-Container-Size"] = str(start), str(size)
        return http_json("GET", self.url + path, h, timeout=timeout)["MediaContainer"]

    def identity(self, timeout: float = 120) -> dict:
        return self.get("/identity", timeout=timeout)

    def transcoding(self) -> int:
        mc = self.get("/status/sessions")
        return sum(1 for m in mc.get("Metadata", []) if m.get("TranscodeSession"))

    def media_problems(self, roots: list[str]) -> dict[str, str]:
        """{path key: problem} for items in the given library folders that Plex couldn't analyse."""
        rootkeys = [key_of(r) + os.sep for r in roots]
        out: dict[str, str] = {}
        for sec in self.get("/library/sections").get("Directory", []):
            if sec["type"] not in ("movie", "show"):
                continue
            if not any(key_of(loc["path"]) + os.sep in rootkeys for loc in sec.get("Location", [])):
                continue
            typ = 1 if sec["type"] == "movie" else 4
            start, size = 0, 1000
            while True:
                mc = self.get(f"/library/sections/{sec['key']}/all?type={typ}", start, size)
                items = mc.get("Metadata", [])
                for it in items:
                    for media in it.get("Media", []):
                        missing = [n for n, f in (("duration", "duration"), ("container", "container"),
                                                   ("video codec", "videoCodec")) if not media.get(f)]
                        if missing:
                            for part in media.get("Part", []):
                                if part.get("file"):
                                    out[key_of(part["file"])] = "Plex shows no " + ", ".join(missing)
                start += len(items)
                if not items or start >= mc.get("totalSize", 0):
                    break
        return out


def parse_server_time(text: str):
    """A Jellyfin/Emby timestamp ("2026-12-11T04:03:50.4935332Z": up to 7 decimals, Z or an offset) as an
    aware UTC datetime, or None."""
    import datetime as _dt
    import re as _re
    m = _re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$", (text or "").strip())
    if not m:
        return None
    frac = (m.group(2) or "0")[:6].ljust(6, "0")
    tz = m.group(3) or "Z"
    tz = "+00:00" if tz == "Z" else (tz if ":" in tz else tz[:3] + ":" + tz[3:])
    try:
        return _dt.datetime.fromisoformat(f"{m.group(1)}.{frac}{tz}").astimezone(_dt.timezone.utc)
    except ValueError:
        return None


class MediaBrowser:
    """Jellyfin or Emby (Jellyfin grew out of Emby; their APIs are the same family). FrameMedic only reads:
    the server's library folders, the items it couldn't read (no duration, streams or video), and whether
    anything is transcoding. `maps` translate the server's paths to this PC's (Docker, another machine)."""

    NAMES = {"jellyfin": "Jellyfin", "emby": "Emby"}

    def __init__(self, kind: str, url: str, key: str, maps: list[tuple[str, str]] | None = None):
        if kind not in self.NAMES:
            raise ValueError(f"not a Jellyfin/Emby kind: {kind}")
        self.kind, self.url, self._key = kind, url.rstrip("/"), key
        self.name = self.NAMES[kind]
        self.maps = [(key_of(r), l) for r, l in (maps or []) if r and l]

    def _headers(self) -> dict:
        if self.kind == "jellyfin":           # Jellyfin's preferred form; X-Emby-Token can be turned off there
            return {"Authorization": f'MediaBrowser Client="FrameMedic", Token="{self._key}"'}
        return {"X-Emby-Token": self._key}

    def get(self, path: str, timeout: float = 120, **params):
        base = self.url + ("/emby" if self.kind == "emby" and not self.url.lower().endswith("/emby") else "")
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        return http_json("GET", f"{base}{path}{q}", self._headers(), timeout=timeout)

    def identity(self, timeout: float = 120) -> dict:
        info = self.get("/System/Info", timeout=timeout) or {}
        return {"version": info.get("Version", ""), "name": info.get("ServerName", "")}

    def library_folders(self) -> list[str]:
        """The server's own paths of its movie and TV library folders."""
        out = []
        for vf in self.get("/Library/VirtualFolders") or []:
            if (vf.get("CollectionType") or "") not in ("movies", "tvshows", "mixed", ""):
                continue
            out += [loc for loc in (vf.get("Locations") or []) if loc]
        return out

    def to_local(self, p: str) -> str | None:
        """This PC's path for a server path, or None when no mapping covers it (and it isn't the same path)."""
        if not p:
            return None
        k = key_of(p)
        for rk, l in self.maps:
            if k == rk or k.startswith(rk + os.sep):
                rest = p[len(rk):].lstrip("\\/")
                return os.path.join(l, rest.replace("/", os.sep)) if rest else l
        return p if os.path.isabs(p) and not p.startswith("/") else None

    def transcoding(self) -> int:
        """Sessions that are playing something through a transcode right now."""
        return sum(1 for ss in (self.get("/Sessions") or [])
                   if ss.get("NowPlayingItem") and ss.get("TranscodingInfo"))

    def _user_id(self) -> str | None:
        users = self.get("/Users") or []
        admin = next((u for u in users if (u.get("Policy") or {}).get("IsAdministrator")), None)
        return (admin or (users[0] if users else {})).get("Id")

    def media_problems(self, roots: list[str], min_age_hours: float = 24.0) -> dict[str, str]:
        """{local path key: problem} for files in the given library folders that the server couldn't read:
        no duration, no streams, or no video. Items added in the last `min_age_hours` are skipped (the
        server may simply not have read them yet)."""
        import datetime as _dt
        rootkeys = [key_of(r) + os.sep for r in roots]
        uid = self._user_id()
        path = "/Items" if self.kind == "jellyfin" else f"/Users/{uid}/Items"
        extra = {"userId": uid} if (self.kind == "jellyfin" and uid) else {}
        cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=min_age_hours)
        out: dict[str, str] = {}
        start, size = 0, 500
        while True:
            page = self.get(path, Recursive="true", IncludeItemTypes="Movie,Episode",
                            Fields="Path,MediaSources,DateCreated", StartIndex=start, Limit=size, **extra) or {}
            items = page.get("Items") or []
            for it in items:
                if it.get("LocationType") == "Virtual" or it.get("IsPlaceHolder"):
                    continue
                when = parse_server_time(it.get("DateCreated") or "")
                if when is not None and when > cutoff:
                    continue                      # just added: the server may not have read it yet
                sources = it.get("MediaSources") or [{"Path": it.get("Path"), "RunTimeTicks": it.get("RunTimeTicks"),
                                                      "MediaStreams": it.get("MediaStreams")}]
                for src in sources:
                    local = self.to_local(src.get("Path") or it.get("Path") or "")
                    if not local:
                        continue
                    k = key_of(local)
                    if not any(k.startswith(r) for r in rootkeys):
                        continue
                    streams = src.get("MediaStreams") or []
                    missing = []
                    if not (src.get("RunTimeTicks") or it.get("RunTimeTicks")):
                        missing.append("duration")
                    if not streams:
                        missing.append("streams")
                    elif not any(st.get("Type") == "Video" for st in streams):
                        missing.append("video")
                    if missing:
                        out[k] = f"{self.name} shows no " + ", ".join(missing)
            start += len(items)
            if not items or start >= int(page.get("TotalRecordCount") or 0):
                break
        return out


def read_kometa_section(text: str, section: str) -> dict:
    """url/token of a top-level section ("sonarr", "radarr", "plex") of a Kometa-style config.yml.
    A tiny purpose-built reader, so no YAML library is needed."""
    import re
    m = re.search(r"^%s:[^\n]*\n((?:[ \t]+.*\n|[ \t]*\n)+)" % re.escape(section), text + "\n", re.M)
    out: dict = {}
    if not m:
        return out
    for line in m.group(1).splitlines():
        mm = re.match(r"[ \t]+(url|token):[ \t]*(\S+)", line)
        if mm and mm.group(1) not in out:
            out[mm.group(1)] = mm.group(2).strip("'\"")
    return out

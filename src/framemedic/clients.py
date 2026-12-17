"""Small HTTP clients for Sonarr / Radarr (API v3), Plex, Jellyfin, Emby, SABnzbd and Bazarr. Keys go in headers,
except SABnzbd's, which its API takes only in the address: no message ever quotes an address."""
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
            raise ApiError("the server redirected to another address, so the request was stopped (the key "
                           "is only ever sent to the address you entered); check the URL in Connections", code)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_SameOriginRedirects)


def scrub(text: str, *secrets: str) -> str:
    """text with every secret (4+ characters) replaced by ***, ignoring case."""
    text = str(text)
    for v in secrets:
        if isinstance(v, str) and len(v) >= 4:
            text = re.sub(re.escape(v), "***", text, flags=re.I)
    return text


VERSION_RE = r"\d+(\.\d+){0,4}([-+][0-9A-Za-z.]{1,20})?"
NAME_RE = r"[A-Za-z0-9][A-Za-z0-9 ._()'-]{0,59}"


def _ok_id(v) -> bool:
    """A record ID as Sonarr/Radarr use them: a positive whole number in their range."""
    return isinstance(v, int) and not isinstance(v, bool) and 0 < v < 2 ** 31


def _year(v) -> str:
    """A release year as Sonarr/Radarr sent it, shown only if it is one."""
    return str(v) if isinstance(v, int) and not isinstance(v, bool) and 1870 <= v <= 2200 else "?"


def is_rooted(p: str) -> bool:
    """A full path: a drive (C:\\...), a share (\\\\server\\...) or a server path starting with /."""
    return isinstance(p, str) and bool(re.match(r"[A-Za-z]:[\\/]|\\\\[^\\]|/(?!/)", p))


def shares_saved_key(text: str, extra_urls=(), strict: bool = False) -> bool:
    """Whether text shares a run with any key saved in FrameMedic (any service's), so it's never shown or kept."""
    if not text:
        return False
    try:
        from . import credstore, settings as settings_mod
        s = settings_mod.load(filtered=False)
        names = credstore.key_names(s)
        for n, _label, _url in names:
            for target in (credstore._v2(n), n):
                raw = credstore.get_secret(target, strict=True)     # an unreadable entry: treated as shared
                if raw and has_key_run(text, credstore._unpack(raw)[0]):
                    return True
        urls = [u for _n, _l, u in names] + [c.get("url", "") for c in s.get("connections", []) if isinstance(c, dict)]
    except Exception:                                      # noqa: BLE001 - can't tell: treat as shared
        return True
    if any(has_key_run(text, v) for u in list(urls) + list(extra_urls) for v in url_secrets(u)):
        return True
    if strict:                                  # short values and service words count too (whole words)
        low = text.lower()
        return any(v.lower() in low for u in list(urls) + list(extra_urls) for v in url_secrets(u, min_len=3, all_parts=True))
    return False


def url_secrets(url: str, min_len: int = 6, all_parts: bool = False) -> list[str]:
    """The parts of a saved address that can be a sign-in value: a user name and password, query values, and
    path segments that look like a token (long, or letters and digits mixed)."""
    out = []
    try:
        u = urllib.parse.urlsplit(url or "")
        out += [x for x in (u.username, u.password) if x]
        out += [v for _k, v in urllib.parse.parse_qsl(u.query, keep_blank_values=False) if v]
        out += [seg for seg in u.path.split("/") if all_parts or seg.lower() not in _SERVICE_WORDS]
        out += [urllib.parse.unquote(x) for x in list(out)]                              # and its decoded form
    except ValueError:
        pass
    return sorted({x for x in out if len(x) >= min_len})


_SERVICE_WORDS = {"sonarr", "radarr", "plex", "jellyfin", "emby", "api", "web", "web/index.html"}


def clean_name(v, secret: str = "", longest: int = 30) -> str | None:
    """A release group or profile name as Sonarr/Radarr sent it, kept only if it's plainly a name: letters,
    digits and . _ - + ( ) and spaces, at most `longest` characters, nothing like a code, an address or part of
    the key."""
    if not isinstance(v, str):
        return None
    v = v.strip()
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ ()+-]*", v) or len(v) > longest
            or re.search(r"[A-Za-z0-9_-]{24,}", v) or scrub_credentials(v) != v or (secret and has_key_run(v, secret))
            or re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", v) or "localhost" in v.lower()):
        return None
    return v


AVOID_SCORE = -10000          # far below a profile's usual minimum score: releases from that group aren't grabbed


def has_key_run(text: str, secret: str) -> bool:
    """True if text contains the key or any run of 8 of its characters (ignoring case). A "key" shorter than 6
    characters isn't a real API key; it's ignored rather than matched everywhere."""
    if not isinstance(secret, str) or len(secret) < 6 or not isinstance(text, str):
        return False
    low, sec = text.lower(), secret.lower()
    runs = [sec[i:i + 8] for i in range(len(sec) - 7)] if len(sec) >= 8 else [sec]
    return any(r in low for r in runs)


def safe_path(value, secret: str = "", limit: int = 400) -> str:
    """A folder path from a server's reply that is safe to show and save: a plain string with no control
    characters, not too long, sharing no run of the key; otherwise ""."""
    t = value.strip() if isinstance(value, str) else ""
    if not t or len(t) > limit or any(ord(ch) < 32 for ch in t) or has_key_run(t, secret):
        return ""
    return t


def safe_field(value, secret: str = "", pattern: str = NAME_RE, limit: int = 60) -> str:
    """A short field from a server's reply (a version, an app or server name) that is safe to show and save:
    plain text matching `pattern`, checked before any shortening, sharing no run of 8 characters with the
    key; otherwise ""."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    t = str(value).strip()
    if not t or len(t) > limit or not re.fullmatch(pattern, t):
        return ""
    return "" if has_key_run(t, secret) else t


_CREDENTIAL_PATTERNS = (
    # a whole cookie header: every name=value in it
    (re.compile(r"(?i)\b(set-cookie|cookie)(\s*[:=]\s*)[^\r\n]+"), lambda m: m.group(1) + m.group(2) + "***"),
    # a whole Authorization header value, whatever its scheme
    (re.compile(r"(?i)\b((?:proxy-)?authorization)(\s*[:=]\s*)[^\r\n;]+"),
     lambda m: m.group(1) + m.group(2) + "***"),
    # an Authorization-style value: Bearer/Basic/Digest/MediaBrowser ... token
    (re.compile(r"(?i)\b(bearer|basic|digest|token|mediabrowser|negotiate|ntlm|kerberos|hawk|hoba|mutual|"
                r"scram-sha-1|scram-sha-256|aws4-hmac-sha256|vapid|privatetoken)(\s+)(?!\*\*\*)[A-Za-z0-9._~+/=:,\"-]{8,}"),
     lambda m: m.group(1) + m.group(2) + "***"),
    # a user name and password inside an address: scheme://user:pass@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,15}://)[^/\s@\"'<>]+@"), lambda m: m.group(1) + "***@"),
    # name=value pairs and headers that carry a credential
    (re.compile(r"(?i)\b(api[_-]?key|apikey|x-api-key|x-plex-token|x-emby-token|x-mediabrowser-token|access[_-]?token"
                r"|refresh[_-]?token|token|passkey|password|passwd|pwd|secret|authorization|auth|session[_-]?id|sid"
                r"|signature|sig|cookie|set-cookie)(\"?'?\s*[=:]\s*\"?'?)(?!\*\*\*)[^\s\"'&,;)<>]+"),
     lambda m: m.group(1) + m.group(2) + "***"),
)


def scrub_credentials(text: str) -> str:
    """Remove sign-in values a server or proxy may put in an answer or an address (not only FrameMedic's own
    keys): Authorization values, user:password@ in addresses, and name=value credentials."""
    text = str(text)
    for rx, repl in _CREDENTIAL_PATTERNS:
        text = rx.sub(repl, text)
    return text


def _redact(text: str, headers: dict) -> str:
    """Remove every header value, and every quoted value inside one (Jellyfin's Token="..."), from text, and any
    other sign-in value the answer carries."""
    parts = []
    for v in headers.values():
        if isinstance(v, str):
            parts += [v] + re.findall(r'"([^"]{4,})"', v)
    return scrub_credentials(scrub(text, *parts))


_API_WORDS = {"api", "v1", "v2", "v3", "system", "status", "config", "mediamanagement", "rootfolder", "series",
              "movie", "queue", "episode", "episodefile", "moviefile", "monitor", "editor", "command", "history",
              "failed", "identity", "library", "sections", "all", "refresh", "sessions", "emby", "info", "users",
              "items", "virtualfolders", "blocklist", "health", "since", "tag", "customformat", "qualityprofile", "notify", "movies", "tdarr"}


def op_of(path: str) -> str:
    """The name of a request, from the path FrameMedic's own code asks for: its first word if it's one of
    FrameMedic's API words, otherwise just "request". Never anything from a saved address or a reply."""
    first = str(path or "").lstrip("/").split("/", 1)[0].split("?", 1)[0]
    return first.lower() if first.lower() in _API_WORDS else "request"


def http_json(method: str, url: str, headers: dict, body=None, timeout: float = 60, op: str = "request"):
    data = None
    h = {"Accept": "application/json", **headers}
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    # the request as FrameMedic's own code names it (op): nothing from the address (a reverse proxy's path you
    # saved, SABnzbd's key) or from a reply (an ID) is ever part of a message
    where = f"{method} {op if op in _API_WORDS else 'request'}"
    try:
        req = urllib.request.Request(url, data=data, headers=h, method=method)
    except ValueError:                      # (its text would quote the whole address)
        raise ApiError(f"{where} -> not a usable address (it needs http:// or https://)") from None
    try:
        with _opener.open(req, timeout=timeout) as r:
            raw = r.read()
    except ApiError as e:
        raise ApiError(_redact(str(e), headers), e.status) from None
    except urllib.error.HTTPError as e:
        # only what FrameMedic itself knows: the request and the status. The answer's text is the server's (or
        # a proxy's) and can carry anything, sign-in values included, so it never goes into a message or log.
        import http
        try:
            phrase = http.HTTPStatus(e.code).phrase
        except ValueError:
            phrase = "error"
        raise ApiError(f"{where} -> HTTP {e.code} {phrase}", e.code) from None
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        # only the kind of failure: an exception's text can quote what the server sent
        kind = type(getattr(e, "reason", e)).__name__
        raise ApiError(f"{where} -> no answer ({'timed out' if 'Timeout' in kind else kind})") from None
    except Exception as e:                  # noqa: BLE001 - a malformed answer (http.client and the like)
        raise ApiError(f"{where} -> the answer couldn't be read ({type(e).__name__})") from None
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        raise ApiError(f"{where} -> the answer wasn't valid JSON") from None


_SECRET_PARAM = re.compile(r"^(r|i)$|api|key|token|pass|auth|sig|secret|sess|rss|uid|user|login|cookie", re.I)
# (newznab feeds put the user's id and API key in "i" and "r")


def release_site(url) -> str | None:
    """The site (scheme://host[:port]/) of a release's page link from Sonarr/Radarr history, for "Report
    broken download": only the site is ever opened, never the link itself, so nothing in the link's path or
    query (a passkey, an API key) can go anywhere. Refused: anything but http(s), a user name or password, a
    local or private address (a Prowlarr/Jackett proxy), and a host name that isn't a plain name (a part that
    looks like a token)."""
    import ipaddress
    if not isinstance(url, str) or not url.strip() or len(url) > 2000 or any(ord(ch) < 32 for ch in url):
        return None
    try:
        u = urllib.parse.urlsplit(url.strip())
        port = u.port
    except ValueError:
        return None
    host = (u.hostname or "").lower().rstrip(".")
    if u.scheme.lower() not in ("http", "https") or not host or u.username is not None or u.password is not None \
            or port == 0:
        return None
    try:
        ip = ipaddress.ip_address(host)
        return None if not ip.is_global else \
            f"{u.scheme.lower()}://{f'[{host}]' if ':' in host else host}{f':{port}' if port else ''}/"
    except ValueError:
        pass
    parts = host.split(".")
    if len(host) > 253 or len(parts) < 2 or host.endswith((".local", ".lan", ".home", ".internal", ".localhost")) \
            or not all(re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", part) for part in parts):
        return None
    for part in parts:                                # a name, not a token (a passkey as a sub-domain)
        if len(part) >= 10 and re.search(r"\d", part) and re.search(r"[a-z]", part):
            return None
        if len(part) >= 16 and re.fullmatch(r"[0-9a-f]+", part):
            return None
    return f"{u.scheme.lower()}://{host}{f':{port}' if port else ''}/"


def configured_site(history_site, sites) -> str | None:
    """For Report broken download: the site from your own list (Settings > Replacement) that the release came
    from. Its address is taken from your list, never from the download history; None if it isn't listed."""
    if not history_site or not isinstance(sites, list):
        return None
    h = (urllib.parse.urlsplit(history_site).hostname or "").lower().rstrip(".")
    for entry in sites:
        if not isinstance(entry, str) or not entry.strip():
            continue
        text = entry.strip() if "://" in entry else "https://" + entry.strip()
        try:
            u = urllib.parse.urlsplit(text)
            port = u.port
        except ValueError:
            continue
        host = (u.hostname or "").lower().rstrip(".")
        if u.scheme.lower() not in ("http", "https") or not host or u.username is not None or port == 0:
            continue
        if h and (h == host or h.endswith("." + host)):
            return f"{u.scheme.lower()}://{f'[{host}]' if ':' in host else host}{f':{port}' if port else ''}/"
    return None


def release_title(title) -> str:
    """A release name from history, safe to show and copy: plain text on one line, no links, at most 300
    characters; "" when it doesn't look like a release name."""
    if not isinstance(title, str):
        return ""
    t = title.strip()
    if not t or re.search(r"[^\s:/@]+:[^\s/@]+@\S", t) or len(t) > 300 or any(ord(ch) < 32 for ch in t) or "://" in t or "www." in t.lower() or \
            re.search(r"(apikey|passkey|token|passw|pwd|secret|[?&](r|i)=)", t, re.I) or scrub_credentials(t) != t:
        return ""
    # a release name has words: letters and separators. A single long run of letters and digits (a key, a
    # passkey, a hash) isn't one
    if not re.search(r"[A-Za-z]", t) or not re.search(r"[ ._-]", t) or \
            any(len(w) >= 16 and re.search(r"\d", w) and re.search(r"[A-Za-z]", w) for w in re.split(r"[ ._()\[\]-]", t)):
        return ""
    return t


def _readable(fn):
    """A record from Sonarr/Radarr missing a field or of the wrong shape is an ApiError (that run skips the
    item), never an exception that stops the run."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **k):
        try:
            return fn(*a, **k)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
            raise ApiError(f"a record from Sonarr/Radarr couldn't be read ({type(e).__name__})") from None
    return wrapper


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
        """This PC's path for a path Sonarr/Radarr sent; "" for one that shares a run of the API key (never
        used, logged or saved). (As in 0.3.0-beta.14: server-rule parsing is on the next-beta list.)"""
        if not p or not isinstance(p, str) or has_key_run(p, self._key):
            return ""
        k = key_of(p)
        for rk, lk, l in self.maps:
            if k == rk or k.startswith(rk + os.sep) or k.startswith(rk + "/"):
                rest = p[len(rk):].lstrip("\\/")
                out = os.path.join(l, rest.replace("/", os.sep))
                return "" if has_key_run(out, self._key) else out
        return p

    def call(self, method, path, body=None, _timeout: float = 60, **params):
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        return http_json(method, f"{self.url}/api/v3{path}{q}", {"X-Api-Key": self._key}, body, timeout=_timeout,
                         op=op_of(path))

    # ---- connection test / discovery
    def status(self, timeout: float = 60) -> dict:
        return self.call("GET", "/system/status", _timeout=timeout)

    def root_folders(self) -> list[dict]:
        """Sonarr/Radarr's library folders: only full paths with nothing in them that looks like part of any
        saved key (a reply can carry any text)."""
        out = []
        reply = self.call("GET", "/rootfolder")
        for r in reply if isinstance(reply, list) else []:
            p = safe_path(r.get("path") if isinstance(r, dict) else None, self._key)
            if p and is_rooted(p) and not shares_saved_key(p, (self.url,)):
                out.append({"path": p})
        return out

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

    def _queue_records(self, timeout: float = 60) -> list[dict]:
        recs, page = [], 1
        while True:
            r = self.call("GET", "/queue", _timeout=timeout, page=page, pageSize=500)
            # a page must be a page: its records and its count; anything else isn't "nothing queued"
            if not isinstance(r, dict) or not isinstance(r.get("records"), list) \
                    or not isinstance(r.get("totalRecords"), int) or isinstance(r.get("totalRecords"), bool) \
                    or any(not isinstance(x, dict) for x in r["records"]):
                raise ApiError("the download queue's answer couldn't be read")
            recs += r["records"]
            if page * 500 >= r["totalRecords"] or not r["records"]:
                break
            if page >= 20:                     # (10,000 entries: an answer that never ends isn't read on)
                raise ApiError("the download queue's answer is too long")
            page += 1
        return recs

    @_readable
    def queued_ids(self) -> set[int]:
        """episodeIds (sonarr) or movieIds (radarr) with something in the download queue."""
        if self._queue is None:
            field = "episodeId" if self.kind == "sonarr" else "movieId"
            self._queue = {x[field] for x in self._queue_records() if x.get(field)}
        return self._queue

    @_readable
    def imports_since(self, since_iso: str) -> tuple[list[str], str | None]:
        """This PC's paths of the files Sonarr/Radarr imported (new downloads and upgrades) since `since_iso`,
        and the newest record's date. Only those paths are kept from its history."""
        r = self.call("GET", "/history/since", _timeout=30, date=since_iso)
        if not isinstance(r, list):
            raise ApiError("its history couldn't be read")
        out, last = [], None
        for h in r:
            if not isinstance(h, dict):
                continue
            d = h.get("date")                  # (any record moves the start on, so none is read twice)
            if isinstance(d, str) and re.fullmatch(r"[0-9T:.\-+Z]{10,40}", d) and (last is None or d > last):
                last = d
            if h.get("eventType") != "downloadFolderImported":
                continue
            p = safe_path(self.to_local((h.get("data") or {}).get("importedPath") or ""), self._key)
            if p and is_rooted(p) and p not in out:
                out.append(p)
        return out, last

    @_readable
    def queue_progress(self) -> dict[int, dict]:
        """{episode or movie id: {"state", "percent", "left"}} from the download queue, read now (never cached):
        Sonarr/Radarr's own state words mapped to fixed text, and numbers. A release name, a status message or
        anything else in the queue is never kept: it can carry any text."""
        field = "episodeId" if self.kind == "sonarr" else "movieId"
        out = {}
        for r in self._queue_records(timeout=15):
            i = r.get(field)
            if not _ok_id(i):
                continue
            size, left = r.get("size"), r.get("sizeleft")
            pct = None
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (size, left)) \
                    and 0 < size < 2 ** 53 and 0 <= left <= size:
                pct = int(round(100 * (size - left) / size))
            out[i] = {"state": queue_state(r), "percent": pct, "left": _duration_s(r.get("timeleft"))}
        return out

    # Sonarr/Radarr's own health checks that mean it can't fetch a new copy now (fixed text: never its message)
    HEALTH_GATES = {"IndexerStatusCheck": "all its indexers are unavailable",
                    "IndexerLongTermStatusCheck": "all its indexers have been unavailable for hours",
                    "DownloadClientCheck": "it can't reach a download client",
                    "DownloadClientStatusCheck": "all its download clients are unavailable"}

    @_readable
    def health_problem(self) -> str | None:
        """Why Sonarr/Radarr can't fetch a new copy right now, from its own health checks, or None. Only errors
        count (some indexers down is a warning: it can still search). Asked once per connection object (one
        scan)."""
        if getattr(self, "_health", None) == "unreadable":        # (asked once per scan, even when it failed)
            raise ApiError("its health checks couldn't be read")
        if not hasattr(self, "_health"):
            self._health = "unreadable"
            r = self.call("GET", "/health")
            if not isinstance(r, list):
                raise ApiError("its health checks couldn't be read")
            found = ""
            for h in r:
                if not isinstance(h, dict) or h.get("source") not in self.HEALTH_GATES:
                    continue
                if h.get("type") == "error":
                    found = self.HEALTH_GATES[h["source"]]
                    break
            self._health = found
        return self._health or None

    @_readable
    def file_record(self, file_id: int) -> dict | None:
        """The episode/movie file record by id, or None if it no longer exists (raises ApiError otherwise)."""
        try:
            return self.call("GET", f"/{'episodefile' if self.kind == 'sonarr' else 'moviefile'}/{int(file_id)}")
        except ApiError as e:
            if e.status == 404:
                return None
            raise

    @_readable
    def match(self, path: str) -> dict | None:
        """The Sonarr episode file / Radarr movie file at local `path`, or None. Its label is the name of your
        own file (or, when it's ambiguous, of its folder), never a title the server sent: a title can be any
        text, a sign-in value of another service included, and labels go into records, notes and logs."""
        r = self._match(path)
        if isinstance(r, dict):
            stem = os.path.splitext(os.path.basename(path))[0]
            r["label"] = (os.path.basename(os.path.dirname(path)) if r.get("ambiguous") else stem) or stem
        return r

    def _match(self, path: str) -> dict | None:
        k = key_of(path)
        if self.kind == "sonarr":
            matches = [s for s in self.series() if k.startswith(key_of(self.to_local(s["path"])) + os.sep)]
            if not matches:
                return None
            deepest = max(len(key_of(self.to_local(s["path"]))) for s in matches)
            best_all = [s for s in matches if len(key_of(self.to_local(s["path"]))) == deepest]
            if len(best_all) > 1:             # two series in the same folder: can't tell which
                return {"ambiguous": True, "label": self._safe_title(best_all[0].get("title"))}
            best = best_all[0]
            sid = best["id"]
            if sid not in self._epfiles:
                self._epfiles[sid] = self.call("GET", "/episodefile", seriesId=sid)
            found = [f for f in self._epfiles[sid] if key_of(self.to_local(f.get("path", ""))) == k]
            if len(found) > 1:                # every record at that path counts, whatever it says it belongs to
                return {"ambiguous": True, "label": self._safe_title(best.get("title"))}
            ef = found[0] if found else None
            if not ef or ef.get("seriesId") != sid:
                return None                   # none, or one that says it belongs to another series: not acted on
            eps = [e for e in self.call("GET", "/episode", seriesId=sid)
                   if e.get("episodeFileId") == ef["id"] and e.get("seriesId") == sid]
            label = self._safe_title(best.get("title")) + " " + ", ".join(
                f"S{e['seasonNumber']:02d}E{e['episodeNumber']:02d}" for e in eps
                if isinstance(e.get("seasonNumber"), int) and isinstance(e.get("episodeNumber"), int))
            return self._checked_match({"parent_id": sid, "file_id": ef["id"], "item_ids": [e["id"] for e in eps],
                                        "monitored": all(e.get("monitored") for e in eps),
                                        "unmonitored_ids": [e["id"] for e in eps if e.get("monitored") is False],
                                        "label": label,
                                        "size": ef.get("size"), "remote_path": ef.get("path"),
                                        "release_group": ef.get("releaseGroup")})
        found = []
        for m in self.movies():
            mf = m.get("movieFile") or {}
            p = mf.get("path") or (os.path.join(m["path"], mf["relativePath"]) if mf.get("relativePath") else "")
            if p and key_of(self.to_local(p)) == k:
                found.append({"parent_id": m.get("id"), "file_id": mf.get("id"), "item_ids": [m.get("id")],
                              "monitored": bool(m.get("monitored")),
                              "unmonitored_ids": [m.get("id")] if m.get("monitored") is False else [],
                              "label": f"{self._safe_title(m.get('title'))} ({_year(m.get('year'))})",
                              "size": mf.get("size"), "remote_path": p, "release_group": mf.get("releaseGroup"),
                              "_owner_ok": mf.get("movieId") in (None, m.get("id"))})
        if len(found) > 1:                    # every record at that path counts, whatever it says it belongs to
            return {"ambiguous": True, "label": found[0]["label"]}
        if not found or not found[0].pop("_owner_ok"):
            return None                       # none, or a file the answer gives another movie: not acted on
        return self._checked_match(found[0])

    # ---- actions
    def delete_file(self, file_id: int):
        self.call("DELETE", f"/{'episodefile' if self.kind == 'sonarr' else 'moviefile'}/{file_id}")

    def ensure_monitored(self, item_ids: list[int]):
        self.set_monitored(item_ids, True)

    def set_monitored(self, item_ids: list[int], monitored: bool):
        if self.kind == "sonarr":
            self.call("PUT", "/episode/monitor", {"episodeIds": item_ids, "monitored": monitored})
        else:
            self.call("PUT", "/movie/editor", {"movieIds": item_ids, "monitored": monitored})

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

    @_readable
    def current_file(self, parent_id: int, item_ids: list[int]) -> str | None:
        """Local path of the file now attached to the item(s), or None."""
        if not (_ok_id(parent_id) and item_ids and all(_ok_id(i) for i in item_ids)):
            return None
        if self.kind == "sonarr":
            eps = [self.call("GET", f"/episode/{i}") for i in item_ids]
            # the episodes asked for, of this series, all in one file
            if not eps or any(not isinstance(ep, dict) or ep.get("id") != i or ep.get("seriesId") != parent_id
                              or not ep.get("hasFile") or not _ok_id(ep.get("episodeFileId"))
                              for ep, i in zip(eps, item_ids)):
                return None                   # arrived only when every episode the old file held has a file
            fid = eps[0]["episodeFileId"]
            ef = self.call("GET", f"/episodefile/{fid}")
            if not isinstance(ef, dict) or ef.get("id") != fid or ef.get("seriesId") != parent_id:
                return None
            return self.to_local(ef.get("path"))
        m = self.call("GET", f"/movie/{parent_id}")
        if not isinstance(m, dict) or m.get("id") != parent_id or not m.get("hasFile"):
            return None
        mf = m.get("movieFile") or {}
        if not isinstance(mf, dict) or mf.get("movieId") not in (None, parent_id):
            return None                         # a file the answer gives another movie: not this one's
        return self.to_local(mf.get("path") or os.path.join(m["path"], mf.get("relativePath", "")))

    def _checked_match(self, m: dict) -> dict | None:
        """A match as Sonarr/Radarr described it, kept only if its IDs are what they must be (positive whole
        numbers) and nothing in it carries part of this connection's key."""
        def ok_id(v):
            return _ok_id(v) and not has_key_run(str(v), self._key)
        if not (ok_id(m.get("parent_id")) and ok_id(m.get("file_id")) and isinstance(m.get("item_ids"), list)
                and m["item_ids"] and all(ok_id(i) for i in m["item_ids"])):
            raise ApiError(f"{self.name} described this file with IDs FrameMedic can't use, so nothing was done")
        m["label"] = self._safe_title(m.get("label"))
        # which of its items weren't monitored (put back after a replacement): only ones it actually holds
        um = m.get("unmonitored_ids")
        m["unmonitored_ids"] = [i for i in um if i in m["item_ids"]] if isinstance(um, list) else []
        if not isinstance(m.get("size"), int) or isinstance(m.get("size"), bool) or not 0 <= m["size"] < 2 ** 50:
            m["size"] = None
        if not isinstance(m.get("remote_path"), str) or has_key_run(m["remote_path"], self._key):
            m["remote_path"] = None
        m["release_group"] = clean_name(m.get("release_group"), self._key)
        return m

    @_readable
    def avoid_group(self, group: str, profile_ids: list | None = None) -> dict:
        """Make Sonarr/Radarr stop grabbing releases from `group`: a custom format matching exactly that release
        group, scored AVOID_SCORE in each quality profile. With profile_ids None it only reads and says what it
        would change: {"format", "pattern", "new", "profiles": [(id, name, score now)]}. With the ids shown it
        makes exactly those changes (only those profiles, and only where the score isn't that already) and
        returns {"format", "added", "changed", "error"}: error says what stopped it, after what was done."""
        if clean_name(group) != group:
            raise ApiError("that release group name can't be used")
        name = f"FrameMedic avoid {group}"
        pattern = "^" + re.escape(group) + "$"
        try:
            cfs = self.call("GET", "/customformat")
        except ApiError as e:
            if e.status == 404:
                raise ApiError(f"it has no custom formats ({'Sonarr v4' if self.kind == 'sonarr' else 'Radarr v3'} "
                               "or later needed)") from e
            raise
        cf = next((c for c in (cfs if isinstance(cfs, list) else []) if isinstance(c, dict)
                   and c.get("name") == name and _ok_id(c.get("id"))), None)
        profiles = [p for p in (self.call("GET", "/qualityprofile") or []) if isinstance(p, dict) and _ok_id(p.get("id"))]

        def score_now(p):
            return next((i.get("score") for i in (p.get("formatItems") or [])
                         if isinstance(i, dict) and cf and i.get("format") == cf["id"]), 0)
        if profile_ids is None:
            def shown(p):
                n = clean_name(p.get("name"), self._key, 60)
                return n if n and not shares_saved_key(n) else f"profile {p['id']}"
            return {"format": name, "pattern": pattern, "new": cf is None,
                    "profiles": [(p["id"], shown(p), score_now(p)) for p in profiles]}
        out = {"format": name, "added": False, "changed": 0, "error": None}
        try:
            if cf is None:
                cf = self.call("POST", "/customformat", {
                    "name": name, "includeCustomFormatWhenRenaming": False,
                    "specifications": [{"name": "Release group", "implementation": "ReleaseGroupSpecification",
                                        "negate": False, "required": True,
                                        "fields": [{"name": "value", "value": pattern}]}]})
                if not isinstance(cf, dict) or not _ok_id(cf.get("id")):
                    raise ApiError("the custom format couldn't be made")
                out["added"] = True
            for p in profiles:
                if p["id"] not in profile_ids or score_now(p) <= AVOID_SCORE:      # (never raised)
                    continue
                items = [i for i in (p.get("formatItems") or []) if isinstance(i, dict)]
                entry = next((i for i in items if i.get("format") == cf["id"]), None)
                if entry is None:
                    items.append({"format": cf["id"], "name": name, "score": AVOID_SCORE})
                else:
                    entry["score"] = AVOID_SCORE
                self.call("PUT", f"/qualityprofile/{p['id']}", {**p, "formatItems": items})
                out["changed"] += 1
        except ApiError as e:
            out["error"] = str(e)
        return out

    def _safe_title(self, title) -> str:
        """A series or movie title as Sonarr/Radarr sent it, made fit to store and log: text only, no control
        characters, at most 120 characters, and withheld if it carries part of this connection's key."""
        if not isinstance(title, str):
            return "(title withheld)"
        t = re.sub(r"[\x00-\x1f\x7f]", " ", title).strip()
        # never stored: an address, anything that looks like a sign-in value or a long code, part of this key
        if (not t or scrub_credentials(t) != t or re.search(r"(?i)[a-z][a-z0-9+.-]*://|[A-Za-z0-9_-]{24,}|[<>]", t)
                or has_key_run(t, self._key)):
            return "(title withheld)"
        return t[:120]

    @_readable
    def set_tag(self, label: str, ids: set, remove_others: bool = True, keep=()) -> int:
        """Give exactly these series/movies (ids) the tag `label`: added where missing, removed from the others
        (unless remove_others is False), never from `keep`. The tag is made only when something needs it.
        Returns how many changed."""
        tags = self.call("GET", "/tag")
        tid = next((t["id"] for t in (tags if isinstance(tags, list) else []) if isinstance(t, dict)
                    and t.get("label") == label and _ok_id(t.get("id"))), None)
        if tid is None:
            if not ids:
                return 0
            t = self.call("POST", "/tag", {"label": label})
            tid = t.get("id") if isinstance(t, dict) else None
            if not _ok_id(tid):
                raise ApiError("the tag couldn't be made")
        sonarr = self.kind == "sonarr"
        items = self.series() if sonarr else self.movies()
        items = [i for i in (items if isinstance(items, list) else []) if isinstance(i, dict) and _ok_id(i.get("id"))]
        have = {i["id"] for i in items if tid in (i.get("tags") or [])}
        exists = {i["id"] for i in items}
        add = sorted((set(ids) & exists) - have)            # (an item deleted there since isn't sent)
        rem = sorted(have - set(ids) - set(keep)) if remove_others else []
        path, field = ("/series/editor", "seriesIds") if sonarr else ("/movie/editor", "movieIds")
        if rem:
            self.call("PUT", path, {field: rem, "tags": [tid], "applyTags": "remove"})
        if add:
            self.call("PUT", path, {field: add, "tags": [tid], "applyTags": "add"})
        return len(add) + len(rem)

    @_readable
    def web_page(self, parent_id: int) -> str | None:
        """The address of the series' or movie's page in Sonarr/Radarr: your own server address plus its page name
        (lowercase letters, digits and hyphens only). Nothing else from the answer goes into it."""
        if not _ok_id(parent_id) or not re.match(r"https?://", self.url, re.I):
            return None
        what = "series" if self.kind == "sonarr" else "movie"
        rec = self.call("GET", f"/{what}/{int(parent_id)}")
        slug = rec.get("titleSlug") if isinstance(rec, dict) and rec.get("id") == parent_id else None
        if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,149}", slug) \
                or has_key_run(slug, self._key) or shares_saved_key(slug, (self.url,)):
            return None                        # (never anything like a key in an address that goes to the browser)
        return f"{self.url}/{what}/{slug}"

    def blocklist_release_of(self, path: str, parent_id: int, item_ids: list[int]) -> str:
        """Mark the download that produced local `path` as failed, which blocklists it."""
        grab = self.find_grab(path, parent_id, item_ids)
        return self.mark_failed(grab) if isinstance(grab, dict) else grab

    def mark_failed(self, grab: dict) -> str:
        rid = grab.get("id")
        if not (isinstance(rid, int) and not isinstance(rid, bool) and rid > 0):
            raise ApiError("its download record has no usable ID, so nothing was blocklisted")
        self.call("POST", f"/history/failed/{rid}")
        # the release title comes from Sonarr/Radarr's history and can carry anything: it's never stored or logged
        return "blocklisted the release it came from"

    @_readable
    def find_grab(self, path: str, parent_id: int, item_ids: list[int], file_id: int | None = None) -> dict | str:
        """The history record of the download that produced local `path` (looked up while the file is still
        there), or a message saying why it couldn't be identified. The file there now came from the newest import
        at that path (the history's own order isn't relied on); where an import records the file's ID it must be
        this file's. Nothing found means nothing is blocklisted."""
        k = key_of(path)
        if self.kind == "sonarr":
            hist = self.call("GET", "/history/series", seriesId=parent_id, episodeId=item_ids[0])
        else:
            hist = self.call("GET", "/history/movie", movieId=parent_id)
        hist = hist if isinstance(hist, list) else hist.get("records", [])
        hist = [h for h in hist if isinstance(h, dict)]

        def fid(h):                                    # the imported file's ID, where the import records it
            d = h.get("data") or {}
            v = next((d[x] for x in d if isinstance(x, str) and x.lower() == "fileid"), None) \
                if isinstance(d, dict) else None
            return int(v) if isinstance(v, (int, str)) and str(v).isdigit() else None
        imps = [h for h in hist if h.get("eventType") == "downloadFolderImported"
                and key_of(self.to_local((h.get("data") or {}).get("importedPath", "") or "")) == k
                and (file_id is None or fid(h) in (None, file_id))]
        imps.sort(key=lambda h: h.get("date") if isinstance(h.get("date"), str) else "", reverse=True)
        imp = imps[0] if imps else None
        if not imp or not imp.get("downloadId"):
            return "could not find the download history for this file, so nothing was blocklisted"
        grabs = [h for h in hist if h.get("eventType") == "grabbed" and h.get("downloadId") == imp["downloadId"]]
        grabs.sort(key=lambda h: h.get("date") if isinstance(h.get("date"), str) else "", reverse=True)
        if not grabs:
            return "found the import but not the matching grab, so nothing was blocklisted"
        # when the import happened, and the size it recorded if any (kept with the grab, never sent anywhere): a
        # file changed after it isn't that download's doing
        d = imp.get("data") if isinstance(imp.get("data"), dict) else {}
        size = next((d[x] for x in d if isinstance(x, str) and x.lower() == "size"), None)
        size = int(size) if isinstance(size, (int, str)) and str(size).isdigit() else None
        return {**grabs[0], "_imported": imp.get("date") if isinstance(imp.get("date"), str) else None,
                "_imported_size": size}

    @_readable
    def grab_has_other_items(self, grab: dict, parent_id: int, item_ids: list[int]) -> bool:
        """The download also brought other episodes (a season or multi-episode pack): blocklisting it would
        blocklist the whole pack and make Sonarr fetch all of them again. When in doubt: True."""
        if self.kind != "sonarr":
            return False
        hist = self.call("GET", "/history/series", seriesId=parent_id)
        hist = hist if isinstance(hist, list) else (hist.get("records") if isinstance(hist, dict) else None)
        if not isinstance(hist, list):
            raise ApiError("its series history couldn't be read")       # (then nothing is blocklisted)
        did = grab.get("downloadId")
        return not did or any(isinstance(h, dict) and h.get("downloadId") == did and h.get("eventType") == "grabbed"
                              and h.get("episodeId") not in item_ids for h in hist)

    def release_of(self, path: str, parent_id: int, item_ids: list[int]) -> dict | str:
        """The release that produced local `path`, from the download history: {title, indexer, site}. site is
        the indexer's or tracker's site (release_site: never the link itself) or None. The download link is
        never read: it carries the indexer's API key. Read-only."""
        grab = self.find_grab(path, parent_id, item_ids)
        if isinstance(grab, str):
            return (f"{self.name} has no download record for this file (its history may have been cleaned up, "
                    "or the file was imported by hand), so FrameMedic can't tell where it came from.")
        data = grab.get("data") or {}
        title = release_title(grab.get("sourceTitle"))
        site = release_site(data.get("nzbInfoUrl") or data.get("infoUrl"))
        indexer = ""                                       # a label from the reply: never shown or kept
        return {"title": "" if has_key_run(title, self._key) or shares_saved_key(title) else title,
                "indexer": indexer,
                "site": None if (site is None or has_key_run(site, self._key)) else site}


def queue_state(r: dict) -> str:
    """A download queue entry's state as fixed text, from Sonarr/Radarr's own state words."""
    def word(k):
        v = r.get(k)
        return v.lower() if isinstance(v, str) else None
    tracked, status, tstat = word("trackedDownloadState"), word("status"), word("trackedDownloadStatus")
    # Sonarr/Radarr's own tracking first: it says what happens to a finished download
    if tracked == "importblocked":
        return "import blocked"
    if tracked == "importing":
        return "importing"
    if tracked in ("failedpending", "failed"):
        return "download failed"
    if tracked == "importpending" and (status == "warning" or tstat == "warning"):
        return "waiting to import, with a warning"
    if tracked == "importpending" or (status == "completed" and tracked in (None, "downloading")):
        return "waiting to import"
    if tracked == "imported":
        return "importing"
    if status == "failed":
        return "download failed"
    if status == "completed":
        return "waiting to import"
    if status == "paused":
        return "paused"
    if status in ("queued", "delay"):
        return "queued"
    if status == "downloadclientunavailable":
        return "download client unavailable"
    if status == "warning" or tstat in ("warning", "error"):
        return "downloading, with a warning"
    return "downloading"


def _duration_s(v) -> int | None:
    """Seconds from a time left such as "01:02:03" or "1.02:03:04" (days.hours), or None."""
    m = re.fullmatch(r"(?:(\d{1,4})\.)?(\d{1,2}):(\d{2}):(\d{2})(?:\.\d+)?", v) if isinstance(v, str) else None
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


class Sabnzbd:
    """SABnzbd (0.4.0, optional): only reads its history, to tell whether the download a broken file came from had
    to be repaired, had missing articles or failed. Its API takes the full API key in the address only (no header):
    every request's message names only the request and its status, never the address."""

    name = "SABnzbd"
    _NZO = re.compile(r"SABnzbd_nzo_[A-Za-z0-9_-]{1,80}")

    def __init__(self, url: str, key: str):
        self.url, self._key = url.rstrip("/"), key

    def _get(self, timeout: float = 15, **params):
        q = urllib.parse.urlencode({**params, "output": "json", "apikey": self._key})
        try:
            r = http_json("GET", f"{self.url}/api?{q}", {}, timeout=timeout, op="history")
        except ApiError as e:
            raise ApiError(scrub(str(e), self._key), e.status) from None
        if isinstance(r, dict) and r.get("status") is False:
            raise ApiError("SABnzbd refused the request (check its full API key, not the NZB key)")
        return r

    def test(self) -> bool:
        r = self._get(mode="history", limit=1)
        return isinstance(r, dict) and isinstance(r.get("history"), dict)

    def download_report(self, nzo_id) -> dict | None:
        """{"failed", "repaired", "missing"} for one download in SABnzbd's history (by the id Sonarr/Radarr keep
        for it), or None when it isn't there. Status is SABnzbd's own; repair and missing articles are read from
        its English log lines, so a translated SABnzbd may not show them."""
        if not isinstance(nzo_id, str) or not self._NZO.fullmatch(nzo_id):
            return None
        slot = None
        for extra in ({}, {"archive": 1}):        # (SABnzbd 4.3+ keeps jobs removed after import in its archive)
            r = self._get(mode="history", nzo_ids=nzo_id, limit=5, **extra)
            slots = ((r or {}).get("history") or {}).get("slots") if isinstance(r, dict) else None
            slot = next((x for x in (slots if isinstance(slots, list) else []) if isinstance(x, dict)
                         and x.get("nzo_id") == nzo_id), None)
            if slot is not None:
                break
        if slot is None:
            return None
        lines = [a for st in (slot.get("stage_log") if isinstance(slot.get("stage_log"), list) else [])
                 if isinstance(st, dict) for a in (st.get("actions") if isinstance(st.get("actions"), list) else [])
                 if isinstance(a, str)]
        text = " ".join(lines)
        m = re.search(r"(\d{1,9}) articles were missing", text)
        return {"failed": slot.get("status") == "Failed",
                "repaired": bool(re.search(r"Repaired in |repair is required", text)),
                "missing": int(m.group(1)) if m else 0}


class Bazarr:
    """Bazarr (0.4.0, optional): asked to search subtitles again for a series or movie once its new copy passed
    its check. Its ids are Sonarr's series id and Radarr's movie id."""

    name = "Bazarr"

    def __init__(self, url: str, key: str):
        self.url, self._key = url.rstrip("/"), key

    def _call(self, method: str, path: str, timeout: float = 15, **params):
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        try:
            return http_json(method, f"{self.url}/api{path}{q}", {"X-API-KEY": self._key}, timeout=timeout,
                             op=op_of(path))
        except ApiError as e:
            raise ApiError(scrub(str(e), self._key), e.status) from None

    def test(self) -> bool:
        r = self._call("GET", "/system/status")
        d = r.get("data") if isinstance(r, dict) else None
        return isinstance(d, dict) and "bazarr_version" in d

    def search(self, kind: str, item_id: int) -> None:
        """Search missing subtitles for Sonarr's series `item_id` (kind "sonarr") or Radarr's movie (kind "radarr")."""
        if not _ok_id(item_id):
            raise ApiError("not an id Bazarr can use")
        if kind == "sonarr":
            self._call("PATCH", "/series", seriesid=item_id, action="search-missing")
        elif kind == "radarr":
            self._call("PATCH", "/movies", radarrid=item_id, action="search-missing")
        else:
            raise ApiError("not a Sonarr or Radarr item")


class Tdarr:
    """Tdarr (0.4.0, optional; checked against Tdarr 2.81): only reads. Which files its workers have open now
    (GET /api/v2/get-nodes), and a file's record, its library and that library's flow (POST /api/v2/cruddb,
    getById). `maps` translate Tdarr's paths to this PC's (Tdarr in Docker or on another machine). The API key is
    optional (Tdarr's own authentication may be off) and goes in the x-api-key header."""

    name = "Tdarr"

    def __init__(self, url: str, key: str = "", maps: list[tuple[str, str]] | None = None):
        self.url, self._key = url.rstrip("/"), key or ""
        self.maps = [(t, l) for t, l in (maps or []) if t and l]

    def _call(self, method: str, path: str, body=None, timeout: float = 10):
        h = {"x-api-key": self._key} if self._key else {}
        try:
            return http_json(method, f"{self.url}/api/v2{path}", h, body, timeout=timeout, op="tdarr")
        except ApiError as e:
            raise ApiError(scrub(str(e), self._key), e.status) from None

    _WIN = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|//)")       # a drive path (either slash) or a share

    def _longest_first(self, side: int):
        return sorted(self.maps, key=lambda m: -len(m[side].replace("\\", "/").rstrip("/")))

    def to_local(self, p: str) -> str | None:
        """This PC's path for a path Tdarr gave. Tdarr on Windows writes drive paths with "/" ("V:/TV/x.mkv")."""
        if not isinstance(p, str) or not p:
            return None
        norm = p.replace("\\", "/")
        norm = norm[:2] + re.sub(r"/{2,}", "/", norm[2:])          # (doubled slashes; a share's // kept)
        if "/../" in norm + "/" or "/./" in norm + "/":            # (".." resolved before any mapping)
            import posixpath
            head = "//" if norm.startswith("//") else (norm[:2] if re.match(r"^[A-Za-z]:", norm) else "")
            norm = head + posixpath.normpath(norm[len(head):])
        for t, loc in self._longest_first(0):
            tn = t.replace("\\", "/").rstrip("/")
            posix = tn.startswith("/") and not tn.startswith("//")       # (a Linux path: case matters)
            a, b = (norm, tn) if posix else (norm.lower(), tn.lower())
            if a == b or a.startswith(b + "/"):
                rest = [x for x in norm[len(tn):].split("/") if x]
                return os.path.join(loc, *rest) if rest else loc
        return os.path.normpath(norm.replace("/", "\\")) if self._WIN.match(p) else None

    def to_server(self, local: str) -> str | None:
        """Tdarr's path for a path on this PC: through a mapping, else the same drive path written as Tdarr on
        Windows writes it ("V:/TV/x.mkv")."""
        if not isinstance(local, str) or not local:
            return None
        ln = os.path.normpath(local)
        k = key_of(ln)
        for t, loc in self._longest_first(1):
            lk = key_of(loc).rstrip(os.sep)
            if k.rstrip(os.sep) == lk or k.startswith(lk + os.sep):
                rest = [x for x in ln[len(os.path.normpath(loc).rstrip("\\")):].split("\\") if x]
                if t.startswith("\\\\"):
                    return "\\".join([t.rstrip("\\/")] + rest)
                return "/".join([t.replace("\\", "/").rstrip("/")] + rest)      # (as Tdarr writes paths)
        if re.match(r"^[A-Za-z]:\\", ln):
            return ln.replace("\\", "/")
        return ln if ln.startswith("\\\\") else None

    def test(self) -> bool:
        return isinstance(self._call("GET", "/get-nodes"), dict)

    def busy_files(self) -> dict[str, str]:
        """{path key: this PC's path} of the files Tdarr's workers have open now."""
        nodes = self._call("GET", "/get-nodes")
        out: dict[str, str] = {}
        for node in (nodes.values() if isinstance(nodes, dict) else []):
            workers = node.get("workers") if isinstance(node, dict) else None
            for w in (workers.values() if isinstance(workers, dict) else []):
                f = w.get("file") if isinstance(w, dict) else None
                if isinstance(f, str) and f and not w.get("idle"):
                    loc = self.to_local(f)
                    if loc:
                        out[key_of(loc)] = loc
        return out

    def _doc(self, collection: str, doc_id):
        if not isinstance(doc_id, str) or not doc_id or len(doc_id) > 2000:
            return None
        r = self._call("POST", "/cruddb", {"data": {"collection": collection, "mode": "getById", "docID": doc_id}})
        return r if isinstance(r, dict) else None

    def flow_note(self, local_path: str, mtime: float | None = None) -> str | None:
        """A few words when Tdarr transcoded this file: which flow did it and when ("Tdarr transcoded it with the
        flow Basic HEVC Video Flow on 2026-08-29"), or None. Only names that are plainly names are shown. With the
        file's modified time: None when the file changed well after Tdarr's transcode (another copy now)."""
        sp = self.to_server(local_path)
        rec = self._doc("FileJSONDB", sp) if sp else None
        if not rec or rec.get("TranscodeDecisionMaker") != "Transcode success":
            return None
        flow = None
        lib = self._doc("LibrarySettingsJSONDB", rec.get("DB"))
        if lib and lib.get("flowId"):
            f = self._doc("FlowsJSONDB", lib.get("flowId"))
            flow = clean_name(f.get("name"), self._key, 60) if f else None
        when = rec.get("lastTranscodeDate")
        day = ""
        ok_when = isinstance(when, (int, float)) and not isinstance(when, bool) and 0 < when < 4e12
        if mtime and (not ok_when or mtime > when / 1000 + 86400):
            return None                            # (changed since Tdarr's transcode, or can't tell: not said)
        if ok_when:
            import datetime as _dt
            day = " on " + _dt.datetime.fromtimestamp(when / 1000).strftime("%Y-%m-%d")
        return "Tdarr transcoded it" + (f" with the flow {flow}" if flow else "") + day


class Plex:
    def __init__(self, url: str, token: str):
        self.url, self._tok = url.rstrip("/"), token

    def get(self, path, start=None, size=None, timeout: float = 120):
        h = {"X-Plex-Token": self._tok}
        if start is not None:
            h["X-Plex-Container-Start"], h["X-Plex-Container-Size"] = str(start), str(size)
        return http_json("GET", self.url + path, h, timeout=timeout, op=op_of(path))["MediaContainer"]

    def identity(self, timeout: float = 120) -> dict:
        """Plex's identity; its version kept only if it shares nothing with this token, any saved key or the
        address in use."""
        r = self.get("/identity", timeout=timeout)
        r = dict(r) if isinstance(r, dict) else {}
        v = safe_field(r.get("version"), self._tok, VERSION_RE, 40)
        r["version"] = "" if shares_saved_key(v, (self.url,)) else v
        return r

    def refresh_folder(self, folder: str, timeout: float = 5) -> bool:
        """Ask Plex to rescan just `folder`, in the movie or TV library holding it (Plex's paths are this PC's).
        False when no library holds it."""
        k = key_of(folder)
        for sec in self.get("/library/sections", timeout=timeout).get("Directory", []):
            if sec.get("type") not in ("movie", "show") or not str(sec.get("key", "")).isdigit():
                continue
            if any(isinstance(loc.get("path"), str) and (k == key_of(loc["path"]) or k.startswith(key_of(loc["path"]) + os.sep))
                   for loc in sec.get("Location", []) if isinstance(loc, dict)):
                http_json("GET", f"{self.url}/library/sections/{sec['key']}/refresh?"
                          + urllib.parse.urlencode({"path": folder}), {"X-Plex-Token": self._tok}, timeout=timeout,
                          op="library")
                return True
        return False

    def transcoding(self, timeout: float = 20) -> int:
        mc = self.get("/status/sessions", timeout=timeout)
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
            if not str(sec.get("key", "")).isdigit():
                continue                       # a library ID is a number: anything else isn't put in a request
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
    if not isinstance(text, str) or len(text) > 40:
        return None
    m = _re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$", text.strip())
    if not m:
        return None
    frac = (m.group(2) or "0")[:6].ljust(6, "0")
    tz = m.group(3) or "Z"
    tz = "+00:00" if tz == "Z" else (tz if ":" in tz else tz[:3] + ":" + tz[3:])
    try:
        return _dt.datetime.fromisoformat(f"{m.group(1)}.{frac}{tz}").astimezone(_dt.timezone.utc)
    except (ValueError, OverflowError):
        return None


class MediaBrowser:
    """Jellyfin or Emby (Jellyfin grew out of Emby; their APIs are the same family). FrameMedic reads the
    server's library folders, the items it couldn't read (no duration, streams or video), and whether anything
    is transcoding; the one thing it asks for is a rescan of a folder a file was moved out of or back into.
    `maps` translate the server's paths to this PC's (Docker, another machine)."""

    NAMES = {"jellyfin": "Jellyfin", "emby": "Emby"}

    def __init__(self, kind: str, url: str, key: str, maps: list[tuple[str, str]] | None = None):
        if kind not in self.NAMES:
            raise ValueError(f"not a Jellyfin/Emby kind: {kind}")
        self.kind, self.url, self._key = kind, url.rstrip("/"), key
        self.name = self.NAMES[kind]
        self.maps = [(key_of(r), l) for r, l in (maps or []) if r and l]
        self.raw_maps = [(r, l) for r, l in (maps or []) if r and l]      # (the server's folder as you wrote it)

    def _headers(self) -> dict:
        if self.kind == "jellyfin":           # Jellyfin's preferred form; X-Emby-Token can be turned off there
            return {"Authorization": f'MediaBrowser Client="FrameMedic", Token="{self._key}"'}
        return {"X-Emby-Token": self._key}

    MAX_PAGES = 1000                     # 500 items a page: half a million items is far beyond any library

    def get(self, path: str, timeout: float = 120, **params):
        base = self.url + ("/emby" if self.kind == "emby" and not self.url.lower().endswith("/emby") else "")
        q = ("?" + urllib.parse.urlencode(params)) if params else ""
        try:
            return http_json("GET", f"{base}{path}{q}", self._headers(), timeout=timeout, op=op_of(path))
        except ApiError as e:
            raise ApiError(scrub(str(e), self._key), e.status) from None
        except Exception as e:                       # a reply that isn't JSON, and the like
            raise ApiError(scrub(f"{self.name} sent an answer FrameMedic couldn't read ({type(e).__name__})",
                                 self._key)) from None

    def _text(self, v, limit: int = 80) -> str:
        """A plain string from the server's reply (a folder path), sharing no run of the key; "" if it's too
        long rather than shortened."""
        return safe_path(v, self._key, limit)

    def identity(self, timeout: float = 120) -> dict:
        info = self.get("/System/Info", timeout=timeout)
        info = info if isinstance(info, dict) else {}
        ver = safe_field(info.get("Version"), self._key, VERSION_RE, 40)
        name = safe_field(info.get("ServerName"), self._key)
        return {"version": "" if shares_saved_key(ver, (self.url,)) else ver,
                "name": "" if shares_saved_key(name, (self.url,)) else name}

    def library_folders(self, timeout: float = 120) -> list[str]:
        """The server's own paths of its movie and TV library folders (plain strings, at most 200)."""
        out = []
        folders = self.get("/Library/VirtualFolders", timeout=timeout)
        for vf in folders if isinstance(folders, list) else []:
            if not isinstance(vf, dict) or (vf.get("CollectionType") or "") not in ("movies", "tvshows", "mixed", ""):
                continue
            locs = vf.get("Locations")
            for loc in locs if isinstance(locs, list) else []:
                t = self._text(loc, 400)
                if t and t not in out and is_rooted(t) and not shares_saved_key(t, (self.url,)):
                    out.append(t)
        return out[:200]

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

    def to_server(self, local: str) -> str | None:
        """The server's path for a path on this PC (the reverse of to_local), or None. The server's part is kept
        exactly as written in the mapping (a Linux server's paths are case-sensitive)."""
        k = key_of(local)
        for r, loc in self.raw_maps:
            lk = key_of(loc).rstrip(os.sep)                     # (a drive root, E:\, too)
            if k.rstrip(os.sep) == lk or k.startswith(lk + os.sep):
                rest = [p for p in local[len(os.path.normpath(loc)):].replace("/", "\\").split("\\") if p]
                sep = "/" if "/" in r or not re.match(r"^[A-Za-z]:|^\\\\", r) else "\\"
                return sep.join([r.rstrip("\\/")] + rest)
        return local if os.path.isabs(local) and not local.startswith("/") else None

    def refresh_folder(self, folder: str, timeout: float = 5) -> bool:
        """Tell the server `folder` changed, so it rescans just that folder; only one inside its own movie or
        TV library folders. False when none holds it."""
        sp = self.to_server(folder)
        if not sp:
            return False
        k = key_of(sp)
        if not any(k == key_of(r) or k.startswith(key_of(r) + os.sep) for r in self.library_folders(timeout)):
            return False
        base = self.url + ("/emby" if self.kind == "emby" and not self.url.lower().endswith("/emby") else "")
        try:
            http_json("POST", f"{base}/Library/Media/Updated", self._headers(),
                      {"Updates": [{"Path": sp, "UpdateType": "Modified"}]}, timeout=timeout, op="library")
        except ApiError as e:
            raise ApiError(scrub(str(e), self._key), e.status) from None
        return True

    def transcoding(self, timeout: float = 20) -> int:
        """Sessions that are playing something through a transcode right now."""
        ss = self.get("/Sessions", timeout=timeout)
        return sum(1 for s in (ss if isinstance(ss, list) else [])
                   if isinstance(s, dict) and s.get("NowPlayingItem") and s.get("TranscodingInfo"))

    def _user_id(self) -> str | None:
        users = self.get("/Users")
        users = [u for u in (users if isinstance(users, list) else []) if isinstance(u, dict)]
        admin = next((u for u in users if isinstance(u.get("Policy"), dict) and u["Policy"].get("IsAdministrator")),
                     None)
        uid = (admin or (users[0] if users else {})).get("Id")
        if uid is None:
            return None
        if not isinstance(uid, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", uid) or has_key_run(uid, self._key):
            raise ApiError(f"{self.name} sent a user id FrameMedic didn't expect")
        return uid

    def media_problems(self, roots: list[str], min_age_hours: float = 24.0, stop=None) -> dict[str, str]:
        """{local path key: problem} for files in the given library folders that the server couldn't read:
        no duration, no streams, or no video. Items added in the last `min_age_hours` are skipped (the
        server may simply not have read them yet). A malformed item is skipped; `stop()` returning True
        (Stop, or the run's time is up) ends it with an error, so the caller keeps the earlier flags."""
        import datetime as _dt
        rootkeys = [key_of(r) + os.sep for r in roots]
        if stop and stop():
            raise ApiError(f"stopped before {self.name}'s library was read")
        uid = self._user_id()
        if self.kind == "emby" and not uid:
            raise ApiError("Emby has no user to read the library as")
        path = "/Items" if self.kind == "jellyfin" else f"/Users/{uid}/Items"
        extra = {"userId": uid} if (self.kind == "jellyfin" and uid) else {}
        cutoff = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=min_age_hours)
        out: dict[str, str] = {}
        start, size, total = 0, 500, None
        self.last_complete = True
        for _ in range(self.MAX_PAGES):
            if stop and stop():
                raise ApiError(f"stopped before {self.name}'s whole library was read")
            page = self.get(path, Recursive="true", IncludeItemTypes="Movie,Episode",
                            Fields="Path,MediaSources,DateCreated", StartIndex=start, Limit=size, **extra)
            if not isinstance(page, dict) or not isinstance(page.get("Items"), list):
                raise ApiError(f"{self.name} sent a library page FrameMedic couldn't read")
            items = page["Items"]
            if total is None:                     # the first answer's count: a growing count can't loop forever
                count = page.get("TotalRecordCount")
                if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                    raise ApiError(f"{self.name} sent a library count FrameMedic couldn't read")
                total = count
            for it in items:
                try:
                    k, why = self._problem(it, cutoff, rootkeys)
                except (AttributeError, TypeError, ValueError):
                    self.last_complete = False    # a malformed item: skip it; earlier flags are kept
                    continue
                if k:
                    out[k] = why
            start += len(items)
            if not items and start < total:       # ended early: not the whole library
                raise ApiError(f"{self.name} stopped sending its library part-way")
            if start >= total:
                if stop and stop():
                    raise ApiError(f"stopped before {self.name}'s library was read")
                return out
        raise ApiError(f"{self.name}'s library didn't end after {self.MAX_PAGES} pages")

    def _problem(self, it, cutoff, rootkeys) -> tuple[str | None, str]:
        """(local path key, problem) for one item the server couldn't read, or (None, "")."""
        if not isinstance(it, dict):
            raise TypeError("not an item")
        if it.get("LocationType") == "Virtual" or it.get("IsPlaceHolder"):
            return None, ""
        when = parse_server_time(it.get("DateCreated"))
        if when is not None and when > cutoff:
            return None, ""                       # just added: the server may not have read it yet
        sources = it.get("MediaSources")
        if not isinstance(sources, list) or not sources:
            sources = [{"Path": it.get("Path"), "RunTimeTicks": it.get("RunTimeTicks"),
                        "MediaStreams": it.get("MediaStreams")}]
        for src in sources:
            if not isinstance(src, dict):
                continue
            p = src.get("Path") or it.get("Path") or ""
            local = self.to_local(p) if isinstance(p, str) and len(p) < 1000 else None
            if not local:
                continue
            k = key_of(local)
            if not any(k.startswith(r) for r in rootkeys):
                continue
            streams = src.get("MediaStreams")
            streams = [st for st in streams if isinstance(st, dict)] if isinstance(streams, list) else []
            missing = []
            if not (src.get("RunTimeTicks") or it.get("RunTimeTicks")):
                missing.append("duration")
            if not streams:
                missing.append("streams")
            elif not any(st.get("Type") == "Video" for st in streams):
                missing.append("video")
            if missing:
                return k, f"{self.name} shows no " + ", ".join(missing)
        return None, ""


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

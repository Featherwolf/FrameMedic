"""Can FrameMedic reach each Sonarr/Radarr connection and Plex? Checked in the background (at start-up,
every few minutes, after a scan and on "Try again"). The last result is kept in state/connections.json
so every page, and the next start, can show it."""
from __future__ import annotations

import json
import os
import re
import time

from . import credstore, paths
from .clients import VERSION_RE, ApiError, Arr, MediaBrowser, Plex, safe_field, scrub

TIMEOUT = 10


def _state_path() -> str:
    return os.path.join(paths.sub("state"), "connections.json")


RESULTS_VERSION = 4      # results saved by earlier versions (which kept the address itself) are ignored


def url_id(url: str) -> str:
    """Which address a saved result was for, without keeping the address (it can hold a sign-in value)."""
    import hashlib
    return hashlib.sha256(("fm-url|" + (url or "")).encode("utf-8")).hexdigest()[:16]


def load() -> dict:
    try:
        with open(_state_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: r for k, r in data.items() if isinstance(r, dict) and r.get("v") == RESULTS_VERSION}


def save(results: dict) -> None:
    results = {k: {**r, "v": RESULTS_VERSION} for k, r in results.items() if isinstance(r, dict)}
    try:
        with open(_state_path(), "w", encoding="utf-8") as f:
            json.dump(results, f)
    except OSError:
        pass


def explain(app: str, url: str, err: str) -> tuple[str, str]:
    """(what went wrong, what to do) in plain words, from a client error."""
    e = err or ""
    m = re.search(r"HTTP (\d{3})", e)
    code = int(m.group(1)) if m else None
    if code in (401, 403):
        if app == "Plex":
            return "Plex refused the token", "Check the Plex token under Connections and try again."
        return f"{app} refused the API key", "Check the API key under Connections (Edit) and try again."
    if code == 404:
        return (f"the address saved under Connections doesn't look like {app}",
                f"Check the URL under Connections, including any URL base set in {app}, and try again.")
    if code and code >= 500:
        return (f"{app} answered with an error (HTTP {code})",
                f"Check that {app} is running properly, then try again.")
    low = e.lower()
    if any(w in low for w in ("refused", "10061", "timed out", "timeout", "unreachable", "10060", "10065",
                              "getaddrinfo", "11001", "name or service", "no route")):
        return ("nothing answered at the address saved under Connections",
                f"Check that {app} is running and the address is right, then try again.")
    m = re.search(r" -> ([A-Za-z0-9 ()'.-]{1,80})$", e)      # FrameMedic's own fixed wording of the failure
    return (f"couldn't connect ({m.group(1)})" if m else "couldn't connect",
            f"Check the {app} settings under Connections and that {app} is running, then try again.")


def _version(v) -> str:
    """A version from a reply, kept only if it shares nothing with any saved key or saved address."""
    from .clients import shares_saved_key
    v = v if isinstance(v, str) else ""
    return "" if not v or shares_saved_key(v) else v


def check_connection(conn: dict) -> dict:
    app = conn["kind"].capitalize()
    res = {"id": conn["id"], "name": conn.get("name") or app, "kind": conn["kind"], "url_id": url_id(conn.get("url", "")),
           "checked": time.time(), "ok": False, "problem": "", "advice": "", "version": ""}
    key, state = credstore.connection_key_for(conn["id"], conn.get("url", ""))
    if state == "moved":
        res["problem"], res["advice"] = credstore.MOVED[0], "Edit the connection and enter its API key again."
        return res
    if state == "unconfirmed":
        res["problem"], res["advice"] = credstore.UNCONFIRMED
        return res
    if not key:
        res["problem"], res["advice"] = "no API key is saved", "Add the API key under Connections (Edit)."
        return res
    try:
        st = Arr(conn["kind"], conn["url"], key).status(timeout=TIMEOUT) or {}
        st = st if isinstance(st, dict) else {}
        app_name = st.get("appName")
        if app_name and str(app_name).lower() != conn["kind"]:
            res["problem"] = f"that address isn't {app}"          # a fixed message: never a name from the reply
            res["advice"] = "Check the URL under Connections and try again."
            return res
        res["ok"], res["version"] = True, _version(safe_field(st.get("version"), key, VERSION_RE, 40))
    except (ApiError, ValueError, OSError) as e:
        res["problem"], res["advice"] = explain(app, "", scrub(str(e), key))
    return res


def check_plex(plex: dict) -> dict:
    url = plex.get("url", "")
    res = {"id": "plex", "name": "Plex", "kind": "plex", "url_id": url_id(url), "checked": time.time(), "ok": False,
           "problem": "", "advice": "", "version": ""}
    tok, state = credstore.plex_token_for(url)
    if state == "moved":
        res["problem"], res["advice"] = credstore.MOVED[0].replace("key", "token"), \
            "Enter the Plex token again under Connections."
        return res
    if state == "unconfirmed":
        res["problem"], res["advice"] = credstore.UNCONFIRMED[0].replace("key", "token"), credstore.UNCONFIRMED[1]
        return res
    if not tok:
        res["problem"], res["advice"] = "no Plex token is saved", "Add the token under Connections."
        return res
    try:
        ident = Plex(url, tok).identity(timeout=TIMEOUT)
        res["version"] = _version(safe_field((ident if isinstance(ident, dict) else {}).get("version"), tok, VERSION_RE, 40))
        res["ok"] = True
    except (ApiError, ValueError, OSError, KeyError, TypeError) as e:
        res["problem"], res["advice"] = explain("Plex", url, scrub(str(e), tok))
    return res


def check_media_server(kind: str, conf: dict) -> dict:
    """Jellyfin or Emby: the API key works and the address really is that server."""
    name = MediaBrowser.NAMES[kind]
    url = conf.get("url", "")
    res = {"id": kind, "name": name, "kind": kind, "url_id": url_id(url), "checked": time.time(), "ok": False,
           "problem": "", "advice": "", "version": ""}
    key, state = credstore.media_key_for(kind, url)
    if state == "moved":
        res["problem"], res["advice"] = credstore.MOVED
        return res
    if state == "unconfirmed":
        res["problem"], res["advice"] = credstore.UNCONFIRMED
        return res
    if not key:
        res["problem"], res["advice"] = f"no {name} API key is saved", "Add the API key under Connections."
        return res
    try:
        ident = MediaBrowser(kind, url, key).identity(timeout=TIMEOUT)
        res["version"], res["ok"] = _version(ident.get("version", "")), True
    except (ApiError, ValueError, OSError, KeyError, TypeError, AttributeError) as e:
        res["problem"], res["advice"] = explain(name, url, scrub(str(e), key))
    return res


def check_all(s: dict) -> dict:
    """Check every enabled connection and media server in use; saves and returns {id: result}."""
    out = {}
    from . import settings as settings_mod
    for c in s.get("connections", []):
        if settings_mod.connected(c):
            out[c["id"]] = check_connection(c)
    if s.get("plex", {}).get("enabled"):
        out["plex"] = check_plex(s["plex"])
    for kind in ("jellyfin", "emby"):
        if s.get(kind, {}).get("enabled"):
            out[kind] = check_media_server(kind, s[kind])
    save(out)
    return out


def failing(s: dict, results: dict | None = None, arr_only: bool = False) -> list[dict]:
    """Results that failed, for connections that are still configured and enabled."""
    results = load() if results is None else results
    from . import settings as settings_mod
    live = {c["id"]: c.get("url", "") for c in s.get("connections", []) if settings_mod.connected(c)}
    if not arr_only:
        live.update({k: s[k].get("url", "") for k in ("plex", "jellyfin", "emby") if s.get(k, {}).get("enabled")})
    # a result is about the address it checked: after an address change (or a restore) it no longer applies
    return [r for k, r in results.items() if k in live and not r.get("ok") and r.get("url_id") == url_id(live[k])]


def result_for(results: dict, key: str, url: str) -> dict | None:
    """The saved check of one connection, only if it checked the address in use now."""
    r = (results or {}).get(key)
    return r if isinstance(r, dict) and r.get("url_id") == url_id(url or "") else None


def message(r: dict) -> str:
    return f"Can't reach {r['name']}: {r['problem']}. {r['advice']}"

"""API keys and tokens live in Windows Credential Manager (per user), never in settings.json.

Uses the Win32 Cred* functions directly through ctypes, so no extra dependency is needed.
On other platforms (only used for development/tests) it falls back to an in-memory store."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sys

from . import APP_ID

_memory: dict[str, str] = {}

if os.name == "nt":
    from ctypes import wintypes

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    ERROR_NOT_FOUND = 1168

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    _adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
    _adv.CredWriteW.restype = wintypes.BOOL
    _adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
    _adv.CredReadW.restype = wintypes.BOOL
    _adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _adv.CredDeleteW.restype = wintypes.BOOL
    _adv.CredFree.argtypes = [ctypes.c_void_p]
    _adv.CredFree.restype = None


def _memory_only() -> bool:
    """Tests and demo data never touch Windows Credential Manager."""
    return os.name != "nt" or bool(os.environ.get("FRAMEMEDIC_TEST_VAULT") or os.environ.get("FRAMEMEDIC_DEMO"))


def _target(name: str) -> str:
    # a copy with its own data folder (FRAMEMEDIC_HOME: a test copy, a portable copy) gets its own keys, so it
    # can never read or overwrite the keys of the copy you use every day
    home = os.environ.get("FRAMEMEDIC_HOME")
    if home:
        tag = hashlib.sha256(os.path.normcase(os.path.abspath(home)).encode("utf-8")).hexdigest()[:10]
        return f"{APP_ID}-{tag}:{name}"
    return f"{APP_ID}:{name}"


def set_secret(name: str, value: str) -> None:
    if _memory_only():
        _memory[name] = value
        return
    blob = value.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob) if blob else None
    cred = CREDENTIALW()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = _target(name)
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)) if buf else None
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = APP_ID
    if not _adv.CredWriteW(ctypes.byref(cred), 0):
        raise OSError(ctypes.get_last_error(), "could not save to Windows Credential Manager")


def get_secret(name: str) -> str:
    if _memory_only():
        return _memory.get(name, "")
    p = ctypes.POINTER(CREDENTIALW)()
    if not _adv.CredReadW(_target(name), CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        return ""
    try:
        c = p.contents
        if not c.CredentialBlobSize:
            return ""
        raw = ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize)
        return raw.decode("utf-16-le")
    finally:
        _adv.CredFree(p)


def delete_secret(name: str) -> None:
    if _memory_only():
        _memory.pop(name, None)
        return
    _adv.CredDeleteW(_target(name), CRED_TYPE_GENERIC, 0)


# ---- every key is tied to the address it was saved for, and is only ever sent there. The key and its
# address are one Credential Manager record ({"fm": 2, "origin": ..., "key": ...}), written in one step, so
# they can never get out of step. A record in the old form (the bare key) belongs to the address in settings.
MOVED = ("the address changed since its key was saved, so FrameMedic won't send the key there",
         "Enter the API key again under Connections.")


def origin_of(url: str) -> str:
    """scheme://host:port of an http(s) URL (lower case, default port filled in), or "" for anything else,
    including a user name or password in the URL and port 0."""
    import urllib.parse
    try:
        u = urllib.parse.urlsplit((url or "").strip())
        port = u.port
    except (ValueError, TypeError, AttributeError):
        return ""
    scheme = (u.scheme or "").lower()
    if scheme not in ("http", "https") or not u.hostname or u.username is not None or u.password is not None \
            or port == 0:
        return ""
    host = u.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}:{port or (443 if scheme == 'https' else 80)}"


def _pack(key: str, origin: str) -> str:
    return json.dumps({"fm": 2, "origin": origin, "key": key})


def _unpack(raw: str) -> tuple[str, str | None]:
    """(key, origin) of a stored record; origin None for a key saved before 0.3.0 (the bare key)."""
    if raw.startswith('{"fm"'):
        try:
            d = json.loads(raw)
            if isinstance(d, dict) and isinstance(d.get("key"), str) and isinstance(d.get("origin"), str):
                return d["key"], d["origin"]
        except ValueError:
            pass
    return raw, None


def _beta2_origin(name: str) -> str:
    """0.3.0-beta.2 kept the addresses in state/key_origins.json: use that record if it exists."""
    from . import paths
    try:
        with open(os.path.join(paths.sub("state"), "key_origins.json"), encoding="utf-8") as f:
            d = json.load(f)
        v = d.get(name) if isinstance(d, dict) else None
        return v if isinstance(v, str) else ""
    except (OSError, ValueError):
        return ""


def _saved_url(name: str, s: dict | None = None) -> str:
    """The address in settings a key belongs to."""
    if s is None:
        from . import settings as settings_mod
        s = settings_mod.load()
    if name.startswith("conn:"):
        return next((c.get("url", "") for c in s.get("connections", []) if c.get("id") == name[5:]), "")
    if name in ("plex", "jellyfin", "emby"):
        return (s.get(name) or {}).get("url", "")
    return ""


def _bound(name: str, s: dict | None = None) -> tuple[str, str]:
    """(key, origin) as saved. A key in the old form is tied, once, to the address it was being used with
    (0.3.0-beta.2's record, else the address in settings) and saved again in the new form."""
    raw = get_secret(name)
    if not raw:
        return "", ""
    key, origin = _unpack(raw)
    if origin is None:
        origin = _beta2_origin(name) or origin_of(_saved_url(name, s))
        if origin:
            set_secret(name, _pack(key, origin))
    return key, origin or ""


def bind_saved_keys(s: dict) -> None:
    """At start-up, before anything can change the settings: tie every key saved by an older version to the
    address it is configured for now (what that version would have sent it to)."""
    names = [f"conn:{c['id']}" for c in s.get("connections", []) if c.get("id")] + ["plex", "jellyfin", "emby"]
    for name in names:
        try:
            _bound(name, s)
        except Exception:
            pass


def key_for(name: str, url: str) -> tuple[str, str]:
    """(key, state) for sending to `url`. state: "ok"; "missing" (nothing saved); or "moved" (saved for
    another address: it's never sent anywhere else; enter it again for the new address)."""
    key, origin = _bound(name)
    if not key:
        return "", "missing"
    want = origin_of(url)
    if not want or want != origin:
        return "", "moved"
    return key, "ok"


def _key_only(name: str) -> str:
    return _unpack(get_secret(name))[0] if get_secret(name) else ""


def _save(name: str, key: str, url: str) -> None:
    origin = origin_of(url)
    if not origin:
        raise ValueError("enter a full http:// or https:// address first")
    set_secret(name, _pack(key, origin))


def connection_key(conn_id: str) -> str:
    """Whether a key is saved (for showing "saved"); to send it, use connection_key_for."""
    return _key_only(f"conn:{conn_id}")


def connection_key_for(conn_id: str, url: str) -> tuple[str, str]:
    return key_for(f"conn:{conn_id}", url)


def set_connection_key(conn_id: str, key: str, url: str) -> None:
    _save(f"conn:{conn_id}", key, url)


def plex_token() -> str:
    """Whether a token is saved (for showing "saved"); to send it, use plex_token_for."""
    return _key_only("plex")


def plex_token_for(url: str) -> tuple[str, str]:
    return key_for("plex", url)


def set_plex_token(token: str, url: str) -> None:
    _save("plex", token, url)


def media_key(kind: str) -> str:
    """Whether a Jellyfin/Emby key is saved (for showing "saved"); to send it, use media_key_for."""
    return _key_only(kind)


def media_key_for(kind: str, url: str) -> tuple[str, str]:
    return key_for(kind, url)


def set_media_key(kind: str, key: str, url: str) -> None:
    _save(kind, key, url)


def mask(value: str) -> str:
    """For display: never show more than the last 4 characters."""
    if not value:
        return ""
    return "•" * 8 + value[-4:]


if __name__ == "__main__" and len(sys.argv) > 1:  # pragma: no cover - manual test helper
    print(bool(get_secret(sys.argv[1])))

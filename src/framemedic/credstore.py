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
    _unbind(name)
    if _memory_only():
        _memory.pop(name, None)
        return
    _adv.CredDeleteW(_target(name), CRED_TYPE_GENERIC, 0)


# ---- every key is tied to the address it was saved for, and is only ever sent there
MOVED = ("the address changed since its key was saved, so FrameMedic won't send the key there",
         "Enter the API key again under Connections.")


def origin_of(url: str) -> str:
    """scheme://host:port of an http(s) URL (lower case, default port filled in), or ""."""
    import urllib.parse
    try:
        u = urllib.parse.urlsplit((url or "").strip())
        port = u.port
    except (ValueError, TypeError, AttributeError):
        return ""
    scheme = (u.scheme or "").lower()
    if scheme not in ("http", "https") or not u.hostname:
        return ""
    return f"{scheme}://{u.hostname.lower()}:{port or (443 if scheme == 'https' else 80)}"


def _origins_file() -> str:
    from . import paths
    return os.path.join(paths.sub("state"), "key_origins.json")


def _origins() -> dict:
    if _memory_only():
        return _memory.setdefault("\0origins", {})          # type: ignore[return-value]
    try:
        with open(_origins_file(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_origins(d: dict) -> None:
    if _memory_only():
        _memory["\0origins"] = d                             # type: ignore[assignment]
        return
    p = _origins_file()
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
    os.replace(tmp, p)


def _bind(name: str, url: str) -> None:
    d = _origins()
    d[name] = origin_of(url)
    _save_origins(d)


def _unbind(name: str) -> None:
    d = _origins()
    if name in d:
        d.pop(name)
        _save_origins(d)


def _saved_url(name: str) -> str:
    """The address in settings a key belongs to (used once, for keys saved before 0.3.0)."""
    from . import settings as settings_mod
    s = settings_mod.load()
    if name.startswith("conn:"):
        return next((c.get("url", "") for c in s.get("connections", []) if c.get("id") == name[5:]), "")
    if name in ("plex", "jellyfin", "emby"):
        return (s.get(name) or {}).get("url", "")
    return ""


def key_for(name: str, url: str) -> tuple[str, str]:
    """(key, state) for sending to `url`. state: "ok"; "missing" (nothing saved); or "moved" (saved for
    another address: it's never sent anywhere else; enter it again for the new address)."""
    key = get_secret(name)
    if not key:
        return "", "missing"
    d = _origins()
    bound = d.get(name)
    if not bound:                        # saved before 0.3.0: tie it to the address it was saved with
        bound = origin_of(_saved_url(name))
        if bound:
            d[name] = bound
            _save_origins(d)
    want = origin_of(url)
    if not want or want != bound:
        return "", "moved"
    return key, "ok"


def connection_key(conn_id: str) -> str:
    """Whether a key is saved (for showing "saved"); to send it, use connection_key_for."""
    return get_secret(f"conn:{conn_id}")


def connection_key_for(conn_id: str, url: str) -> tuple[str, str]:
    return key_for(f"conn:{conn_id}", url)


def set_connection_key(conn_id: str, key: str, url: str) -> None:
    set_secret(f"conn:{conn_id}", key)
    _bind(f"conn:{conn_id}", url)


def plex_token() -> str:
    """Whether a token is saved (for showing "saved"); to send it, use plex_token_for."""
    return get_secret("plex")


def plex_token_for(url: str) -> tuple[str, str]:
    return key_for("plex", url)


def set_plex_token(token: str, url: str) -> None:
    set_secret("plex", token)
    _bind("plex", url)


def media_key(kind: str) -> str:
    """Whether a Jellyfin/Emby key is saved (for showing "saved"); to send it, use media_key_for."""
    return get_secret(kind)


def media_key_for(kind: str, url: str) -> tuple[str, str]:
    return key_for(kind, url)


def set_media_key(kind: str, key: str, url: str) -> None:
    set_secret(kind, key)
    _bind(kind, url)


def mask(value: str) -> str:
    """For display: never show more than the last 4 characters."""
    if not value:
        return ""
    return "•" * 8 + value[-4:]


if __name__ == "__main__" and len(sys.argv) > 1:  # pragma: no cover - manual test helper
    print(bool(get_secret(sys.argv[1])))

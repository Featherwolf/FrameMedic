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
    _adv.CredEnumerateW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                    ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(CREDENTIALW)))]
    _adv.CredEnumerateW.restype = wintypes.BOOL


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


def get_secret(name: str, strict: bool = False) -> str:
    """The saved value, or "" if there is none. strict: any failure other than "there's no such entry" raises
    VaultError (an unreadable vault is never taken for an empty one)."""
    if _memory_only():
        return _memory.get(name, "")
    p = ctypes.POINTER(CREDENTIALW)()
    if not _adv.CredReadW(_target(name), CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        err = ctypes.get_last_error()
        if strict and err != 1168:                 # 1168: there's no such entry
            raise VaultError(f"Credential Manager couldn't be read (error {err})")
        return ""
    try:
        c = p.contents
        if not c.CredentialBlobSize:
            return ""
        raw = ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize)
        try:
            return raw.decode("utf-16-le")
        except UnicodeDecodeError:
            if strict:
                raise VaultError("a saved entry couldn't be read") from None
            return ""
    finally:
        _adv.CredFree(p)


def every_key_strict(name: str) -> list[str]:
    """Every key saved under name, where this version and earlier versions keep it, each read once and
    strictly (for removing them from an export: a read that fails stops it)."""
    out = []
    for target in (_v2(name), name):
        raw = get_secret(target, strict=True)
        if raw:
            out.append(_unpack(raw)[0])
    return out


class VaultError(OSError):
    pass


def delete_secret(name: str) -> None:
    """Remove a key: the current record and anything an older version kept."""
    for n in (name, "v2:" + name):
        if _memory_only():
            _memory.pop(n, None)
        else:
            _adv.CredDeleteW(_target(n), CRED_TYPE_GENERIC, 0)


# ---- every key is tied to the address it was saved for, and is only ever sent there.
# Since 0.3.0 a key is stored with its address as one record ({"fm": 2, "origin": ..., "key": ...}), written in
# one step, under a name older versions don't read ("v2:<name>"), so going back to an older version can never
# hand it a record it would misread: it simply asks for the key again. A key saved by an older version (under
# the plain name) is never sent until you confirm, once, the address it belongs to; looking a key up never
# writes anything.
MOVED = ("the address changed since its key was saved, so FrameMedic won't send the key there",
         "Enter the API key again under Connections.")
UNCONFIRMED = ("its key was saved by an older version of FrameMedic, so it isn't used until you confirm its "
               "address", "Confirm it on the Connections page.")
LABELS = {"plex": "Plex", "jellyfin": "Jellyfin", "emby": "Emby", "sabnzbd": "SABnzbd", "bazarr": "Bazarr",
          "tdarr": "Tdarr"}
SERVICES = ("sabnzbd", "bazarr", "tdarr")            # other services with a key of their own (0.4.0)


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


RECORD = 3          # records this version wrote (saved or confirmed by you). Earlier 0.3.0 betas wrote 2,
                    # sometimes for a guessed address: those are confirmed again like any older key.


def _pack(key: str, origin: str) -> str:
    return json.dumps({"fm": RECORD, "origin": origin, "key": key})


def _unpack(raw: str) -> tuple[str, str | None]:
    """(key, origin) of a stored value; origin None unless this version wrote it (a bare key from before
    0.3.0, or an earlier beta's record whose address may have been a guess)."""
    if raw.startswith('{"fm"'):
        try:
            d = json.loads(raw)
            if isinstance(d, dict) and isinstance(d.get("key"), str) and isinstance(d.get("origin"), str):
                return d["key"], (d["origin"] if d.get("fm") == RECORD else None)
        except ValueError:
            pass
    return raw, None


def _read(name: str) -> tuple[str, bool]:
    """(raw record, legacy): one read of the current record, else of the old one (legacy=True)."""
    raw = get_secret(_v2(name))
    if raw:
        return raw, False
    return get_secret(name), True


def _v2(name: str) -> str:
    return "v2:" + name


def _record(name: str, raw_legacy: tuple[str, bool] | None = None) -> tuple[str, str | None, bool]:
    """(key, origin, legacy): the key and the address it's tied to. origin None when it isn't trusted: a key
    kept where older versions look, or a record an earlier beta wrote. Read-only."""
    raw, legacy = raw_legacy if raw_legacy is not None else _read(name)
    if not raw:
        return "", "", False
    key, origin = _unpack(raw)
    return key, (None if legacy else origin), legacy


def key_for(name: str, url: str) -> tuple[str, str]:
    """(key, state) for sending to `url`. state: "ok"; "missing" (nothing saved); "moved" (saved for another
    address: never sent anywhere else; enter it again); or "unconfirmed" (saved by an older version: confirm
    its address first). Never writes anything."""
    key, origin, _ = _record(name)
    if not key:
        return "", "missing"
    if origin is None:
        return "", "unconfirmed"
    want = origin_of(url)
    if not want or want != origin:
        return "", "moved"
    return key, "ok"


def _save(name: str, key: str, url: str) -> None:
    origin = origin_of(url)
    if not origin:
        raise ValueError("enter a full http:// or https:// address first")
    set_secret(_v2(name), _pack(key, origin))
    if not delete_old(name):         # start-up tries again (migrate_saved_keys)
        import logging
        logging.getLogger("framemedic").warning("couldn't remove an old copy of a saved key; will try again")


def delete_old(name: str) -> bool:
    """Remove a key from where older versions kept it (so going back to one can't use it). True if it's gone."""
    if _memory_only():
        _memory.pop(name, None)
        return True
    if _adv.CredDeleteW(_target(name), CRED_TYPE_GENERIC, 0):
        return True
    return ctypes.get_last_error() == ERROR_NOT_FOUND


def key_names(s: dict) -> list[tuple[str, str, str]]:
    """(name, label, url) of every key the settings can use."""
    out = [(f"conn:{c['id']}", c.get("name") or c.get("kind", "").capitalize(), c.get("url", ""))
           for c in s.get("connections", []) if c.get("id")]
    # (SABnzbd's and Bazarr's addresses only by their site: a url_base like /sabnzbd or /sab is no secret, and as one
    # it would hide ordinary names, "Sabrina", wherever keys are screened)
    return out + [(k, LABELS[k], (s.get(k) or {}).get("url", "")) for k in ("plex", "jellyfin", "emby")] + \
        [(k, LABELS[k], origin_of((s.get(k) or {}).get("url", ""))) for k in SERVICES]


NOTIFY_NAMES = ("notify-ntfy", "notify-discord")


def export_names(s: dict) -> list[tuple[str, str, str]]:
    """key_names plus the notification secrets (an ntfy topic, a Discord webhook): everything an export strips.
    Those two aren't screened like keys elsewhere: no server FrameMedic reads ever gets them, and a topic can be
    an ordinary word ("movies") that would then hide real folder names."""
    n = s.get("notify") or {}
    return key_names(s) + [("notify-ntfy", "ntfy", n.get("ntfy_server", "")),
                           ("notify-discord", "Discord", "https://discord.com")]


def _in_use(s: dict) -> set[str]:
    """Names of the keys the settings actually use: connected, enabled connections and media servers on."""
    names = {f"conn:{c['id']}" for c in s.get("connections", [])
             if c.get("id") and c.get("enabled", True) and c.get("connected", True)}
    return names | {k for k in ("plex", "jellyfin", "emby", *SERVICES) if (s.get(k) or {}).get("enabled")}


def _stamp(raw: str) -> str:
    """Identifies a record as it is now, so a confirmation applies to exactly the record you saw."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def unconfirmed(s: dict) -> list[tuple[str, str, str, str, str]]:
    """(name, label, url, origin, stamp) of each key in use that was saved by an older version and whose address
    hasn't been confirmed. origin is the exact address it would be tied to (scheme://host:port)."""
    used = _in_use(s)
    out = []
    for n, label, url in key_names(s):
        if n not in used:
            continue
        raw, legacy = _read(n)
        key, origin, _ = _record(n, (raw, legacy))
        if key and origin is None:
            out.append((n, label, url, origin_of(url), _stamp(raw)))
    return out


def confirm(name: str, url: str, stamp: str) -> None:
    """You confirmed that the old key (the record identified by `stamp`) belongs to `url`: tie it there."""
    raw, legacy = _read(name)                     # one read: the stamp and the key come from the same record
    key, origin, _ = _record(name, (raw, legacy))
    if not key or origin is not None:
        return
    if _stamp(raw) != stamp:
        raise ValueError("the saved key changed since you looked; check it again")
    _save(name, key, url)


def old_names() -> list[str]:
    """Every key FrameMedic keeps where versions before 0.3.0 look (the plain names), including ones for
    connections no longer in the settings (a restore could bring them back)."""
    if _memory_only():
        return [n for n in _memory if not n.startswith(("v2:", "\0"))]
    prefix = _target("")
    count = wintypes.DWORD()
    creds = ctypes.POINTER(ctypes.POINTER(CREDENTIALW))()
    if not _adv.CredEnumerateW(prefix + "*", 0, ctypes.byref(count), ctypes.byref(creds)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return []                                # none at all
        raise OSError(err, "couldn't list FrameMedic's saved keys in Windows Credential Manager")
    try:
        names = [creds[i].contents.TargetName for i in range(count.value)]
    finally:
        _adv.CredFree(creds)
    return [n[len(prefix):] for n in names if n and n.startswith(prefix) and not n[len(prefix):].startswith("v2:")]


def clear_old_names() -> list[str]:
    """Before going back to a version before 0.3.0: remove every key it could read, so it can't misuse one
    (it asks for keys again). Returns the names that couldn't be removed (then don't go back); raises OSError
    if the saved keys can't even be listed (then don't go back either)."""
    failed = [n for n in old_names() if not delete_old(n)]
    return failed + [n for n in old_names() if n not in failed]


def start_up(settings_mod) -> None:
    """At start-up, before anything else: finish key clean-ups, and remove key-bearing saved folders from the
    settings file itself (reading settings always leaves them out; this removes them for good)."""
    raw = settings_mod.load(filtered=False)
    migrate_saved_keys(raw)
    if settings_mod._drop_key_folders(raw):
        settings_mod.save(raw)


def _forget_folders_of(conn_id: str, old_key: str) -> None:
    """A connection's key was replaced: remove saved folders that share a run of the old key as well."""
    if not old_key:
        return
    from . import settings as settings_mod
    raw = settings_mod.load(filtered=False)
    if settings_mod._drop_key_folders(raw, {conn_id: [old_key]}):
        settings_mod.save(raw)


def migrate_saved_keys(s: dict) -> None:
    """At start-up: where a key already has its current record, remove any copy left where older versions
    look (a clean-up that failed earlier). Keys saved by an older version wait for you to confirm them."""
    for name, _, _ in key_names(s):
        try:
            if get_secret(_v2(name)) and get_secret(name):
                delete_old(name)
        except Exception:
            pass


def _key_only(name: str) -> str:
    return _record(name)[0]


def connection_key(conn_id: str) -> str:
    """Whether a key is saved (for showing "saved"); to send it, use connection_key_for."""
    return _key_only(f"conn:{conn_id}")


def connection_key_for(conn_id: str, url: str) -> tuple[str, str]:
    return key_for(f"conn:{conn_id}", url)


def set_connection_key(conn_id: str, key: str, url: str) -> None:
    old = _record(f"conn:{conn_id}")[0]
    if old and old != key:
        _forget_folders_of(conn_id, old)   # first: if that can't be saved, the old key stays and nothing changes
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

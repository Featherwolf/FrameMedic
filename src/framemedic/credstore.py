"""API keys and tokens live in Windows Credential Manager (per user), never in settings.json.

Uses the Win32 Cred* functions directly through ctypes, so no extra dependency is needed.
On other platforms (only used for development/tests) it falls back to an in-memory store."""
from __future__ import annotations

import ctypes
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


def _target(name: str) -> str:
    return f"{APP_ID}:{name}"


def set_secret(name: str, value: str) -> None:
    if os.name != "nt":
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
    if os.name != "nt":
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
    if os.name != "nt":
        _memory.pop(name, None)
        return
    _adv.CredDeleteW(_target(name), CRED_TYPE_GENERIC, 0)


def connection_key(conn_id: str) -> str:
    return get_secret(f"conn:{conn_id}")


def set_connection_key(conn_id: str, key: str) -> None:
    set_secret(f"conn:{conn_id}", key)


def plex_token() -> str:
    return get_secret("plex")


def set_plex_token(token: str) -> None:
    set_secret("plex", token)


def media_key(kind: str) -> str:
    """The API key of the Jellyfin or Emby server ("jellyfin" / "emby")."""
    return get_secret(kind)


def set_media_key(kind: str, key: str) -> None:
    set_secret(kind, key)


def mask(value: str) -> str:
    """For display: never show more than the last 4 characters."""
    if not value:
        return ""
    return "•" * 8 + value[-4:]


if __name__ == "__main__" and len(sys.argv) > 1:  # pragma: no cover - manual test helper
    print(bool(get_secret(sys.argv[1])))

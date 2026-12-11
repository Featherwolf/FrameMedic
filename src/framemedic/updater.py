"""In-app updates from the project's GitHub releases.

Flow: check the latest release -> download FrameMedic.exe and its .sha256 -> verify the checksum ->
rename the running exe to FrameMedic.old.exe (Windows allows renaming a running program, not
overwriting it) -> move the new exe into place -> restart. The old copy is deleted on the next start.
Only https://github.com/<repo>/releases/download/... URLs are accepted."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import urllib.parse

from . import UPDATE_REPO, __version__, paths

API = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
API_LIST = f"https://api.github.com/repos/{UPDATE_REPO}/releases?per_page=50"
PAGE = f"https://github.com/{UPDATE_REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{UPDATE_REPO}/releases/download/"
PORTABLE_NAME = "FrameMedic-Portable.exe"    # the portable download, from 0.3.0
EXE_NAME = "FrameMedic.exe"                  # the same file, still attached for versions before 0.3.0
SETUP_NAME = "FrameMedic-Setup.exe"
APP_ID = "{93E3F1F9-9958-4B6F-86F2-12217A6C82A2}"     # the installer's AppId
INSTALLED_EXE = "FrameMedic.exe"                      # the name the installer gives the exe


class UpdateError(RuntimeError):
    pass


class PublishError(UpdateError):
    """The new version was checked and is fine, but couldn't be put in place here (Save to Downloads can help)."""


def parse_version(v: str) -> tuple:
    """(major, minor, patch, pre) where pre sorts a beta before its final release: 0.2.0-beta.1 < 0.2.0."""
    v = (v or "").lstrip("vV")
    core, _, pre = v.partition("-")
    nums = [int(n) for n in re.findall(r"\d+", core)[:3]]
    nums += [0] * (3 - len(nums))
    pre_n = re.findall(r"\d+", pre)
    return (*nums, (int(pre_n[0]) if pre_n else 0) if pre else 10 ** 6)


def is_newer(candidate: str, current: str = __version__) -> bool:
    return parse_version(candidate) > parse_version(current)


ALLOWED_HOSTS = ("github.com", "api.github.com", "objects.githubusercontent.com",
                 "release-assets.githubusercontent.com", "github-releases.githubusercontent.com")


class _GitHubOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme != "https" or (u.hostname or "").lower() not in ALLOWED_HOSTS:
            raise UpdateError(f"the download was redirected somewhere unexpected ({u.hostname}); nothing was changed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_GitHubOnly)


def _get(url: str, timeout: float = 20):
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or (u.hostname or "").lower() not in ALLOWED_HOSTS:
        raise UpdateError(f"refusing to download from {u.hostname or url}; nothing was changed")
    req = urllib.request.Request(url, headers={"User-Agent": f"FrameMedic/{__version__}",
                                               "Accept": "application/vnd.github+json"})
    try:
        return _opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        raise UpdateError(f"GitHub answered HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise UpdateError(f"couldn't reach GitHub ({getattr(e, 'reason', e)})") from None


def safe_link(url: str) -> bool:
    """A link FrameMedic opens from release notes or its update dialogs: only this project's pages on GitHub."""
    return isinstance(url, str) and url.startswith((f"https://github.com/{UPDATE_REPO}/", "https://ko-fi.com/"))


def open_link(url) -> None:
    import webbrowser
    u = url.toString() if hasattr(url, "toString") else str(url)
    if safe_link(u):
        webbrowser.open(u)


TAG_RE = r"v?\d{1,4}\.\d{1,4}\.\d{1,4}(-[a-z]{1,10}\.\d{1,4})?"


def asset_url(tag: str, name: str) -> str:
    """The only address a release file of this project can be downloaded from: its tag and its own name."""
    return f"{DOWNLOAD_PREFIX}{tag}/{name}"


def _bound(info: dict, kind: str) -> tuple[str, str]:
    """The download and checksum addresses for kind ("exe" or "setup"), each checked to be exactly this
    release's file of that name (never another file of the same release, such as the installer in place of the
    portable app). Also for update details saved by an earlier version."""
    tag = info.get("tag") or ("v" + str(info.get("version") or ""))
    if not isinstance(tag, str) or not re.fullmatch(TAG_RE, tag):
        raise UpdateError("unexpected release version; nothing was changed")
    if kind == "setup":
        url, sha_url, names = info.get("setup_url"), info.get("setup_sha_url"), (SETUP_NAME,)
    else:
        url, sha_url, names = info.get("exe_url"), info.get("sha_url"), (PORTABLE_NAME, EXE_NAME)
    if not url:
        raise UpdateError("this release has no installer" if kind == "setup" else "this release has no download")
    if not any(url == asset_url(tag, n) and sha_url == asset_url(tag, n + ".sha256") for n in names):
        raise UpdateError("unexpected download address; nothing was changed")
    return url, sha_url


def parse_release(data: dict) -> dict:
    assets = {a.get("name"): a for a in data.get("assets", [])}
    exe, sha = assets.get(PORTABLE_NAME), assets.get(PORTABLE_NAME + ".sha256")
    if not exe or not sha:                       # releases before 0.3.0 had only FrameMedic.exe
        exe, sha = assets.get(EXE_NAME), assets.get(EXE_NAME + ".sha256")
    setup, setup_sha = assets.get(SETUP_NAME), assets.get(SETUP_NAME + ".sha256")
    if not exe or not sha:
        raise UpdateError("the latest release doesn't include FrameMedic-Portable.exe and its checksum")
    tag = data.get("tag_name") or ""
    if not isinstance(tag, str) or not re.fullmatch(TAG_RE, tag):
        raise UpdateError("the release has a version FrameMedic doesn't recognise")
    for a in (exe, sha, setup, setup_sha):       # each file only from its own name in this release
        if a and a.get("browser_download_url") != asset_url(tag, a.get("name") or ""):
            raise UpdateError("unexpected download address in the release")
    info = {"version": tag.lstrip("vV"), "tag": tag,
            # a beta by its version, whatever the release says (a beta marked as a final release is still a beta)
            "prerelease": bool(data.get("prerelease")) or "-" in tag,
            "notes": data.get("body") or "", "published": data.get("published_at", ""),
            "exe_url": exe["browser_download_url"], "sha_url": sha["browser_download_url"],
            "size": exe.get("size") or 0, "page": f"https://github.com/{UPDATE_REPO}/releases/tag/{tag}",
            "setup_url": "", "setup_sha_url": "", "setup_size": 0}
    if setup and setup_sha:
        info.update(setup_url=setup["browser_download_url"], setup_sha_url=setup_sha["browser_download_url"],
                    setup_size=setup.get("size") or 0)
    return info


def latest(fetch=None, include_betas: bool | None = None) -> dict:
    """The latest published release (raises UpdateError). With beta versions on (Settings > App > Updates),
    the newest release including pre-releases."""
    if include_betas is None and fetch is None:
        try:
            from . import settings as settings_mod
            include_betas = bool(settings_mod.load()["updates"].get("include_betas"))
        except Exception:
            include_betas = False
    if include_betas and fetch is None:
        rels = releases()
        if not rels:
            raise UpdateError("no releases found")
        info = max(rels, key=lambda r: parse_version(r["version"]))
    else:
        if fetch is None:
            with _get(API) as r:
                data = json.loads(r.read())
        else:
            data = fetch()
        info = parse_release(data)
    _save_state(last_check=time.time(), latest=info)
    return info


# test builds that were replaced before the final release, and must never be installed again: their key
# handling was changed after review (going back to one could misread keys saved since)
SUPERSEDED = {"0.3.0-beta.1", "0.3.0-beta.2", "0.3.0-beta.3", "0.3.0-beta.4"}


def releases(fetch=None) -> list[dict]:
    """Every published release that can be installed, newest first (betas marked "prerelease"); superseded
    test builds are left out."""
    if fetch is None:
        with _get(API_LIST) as r:
            data = json.loads(r.read())
    else:
        data = fetch()
    out = []
    for rel in data if isinstance(data, list) else []:
        if rel.get("draft"):
            continue
        try:
            r = parse_release(rel)
        except UpdateError:
            continue                       # very old releases without the exe and its checksum
        if r["version"] not in SUPERSEDED:
            out.append(r)
    out.sort(key=lambda r: parse_version(r["version"]), reverse=True)
    return out


def pending_update() -> dict | None:
    """The newer release found by the last check, unless it was skipped, superseded or is already installed."""
    st = load_state()
    info = st.get("latest")
    if not isinstance(info, dict) or not info.get("version"):
        return None
    if st.get("skipped") == info["version"] or not is_newer(info["version"]) or info["version"] in SUPERSEDED:
        return None
    try:
        _bound(info, "exe")                       # saved by an earlier version: still only this release's files
    except UpdateError:
        return None
    if info.get("prerelease") or "-" in str(info["version"]):
        try:
            from . import settings as settings_mod
            if not settings_mod.load()["updates"].get("include_betas"):
                return None               # betas switched off since this was found
        except Exception:
            return None
    return info


def expected_sha256(text: str) -> str:
    m = re.search(r"\b([0-9a-fA-F]{64})\b", text or "")
    if not m:
        raise UpdateError("the checksum file is unreadable")
    return m.group(1).lower()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def download(info: dict, progress=None, cancel: threading.Event | None = None, opener=None,
             kind: str = "exe") -> str:
    """Download and verify the new exe (kind="exe") or installer (kind="setup")."""
    opener = opener or _get
    import tempfile
    d = tempfile.mkdtemp(prefix="update-", dir=paths.sub("updates"))
    url, sha_url = _bound(info, kind)            # exactly this release's file of that kind
    if kind == "setup":
        size = info.get("setup_size")
        dest = os.path.join(d, "FrameMedic-Setup.exe")             # a fixed name in a fresh folder
    else:
        size = info.get("size")
        dest = os.path.join(d, "FrameMedic-Portable.exe")          # a fixed name in a fresh folder
    with opener(sha_url) as r:
        want = expected_sha256(r.read().decode("utf-8", "replace"))
    part = dest + ".part"
    with opener(url) as r, open(part, "wb") as f:
        total = int(r.headers.get("Content-Length") or size or 0)
        done = 0
        while True:
            if cancel is not None and cancel.is_set():
                f.close()
                os.remove(part)
                raise UpdateError("download cancelled")
            b = r.read(256 * 1024)
            if not b:
                break
            f.write(b)
            done += len(b)
            if progress:
                progress(done, total)
    got = sha256_file(part)
    if got != want:
        os.remove(part)
        raise UpdateError("the download doesn't match its published checksum; nothing was changed")
    os.replace(part, dest)
    _verified[dest] = want
    return dest


_verified: dict[str, str] = {}      # staged file -> the checksum it was verified against


class _Held:
    """A download held open (nobody can change, replace or rename it) after its checks, until it's used."""

    def __init__(self, path: str, kind: str):
        self.path, self.kind, self.f = path, kind, None

    def __enter__(self):
        if os.name == "nt":
            from . import winfile
            self.f = winfile.Handle(self.path, winfile.GENERIC_READ, winfile.SHARE_READ)
            want = _verified.get(self.path)
            if not want or self.f.sha256() != want:      # the published file, read through the hold
                self.f.close()
                raise UpdateError("the downloaded file changed after it was checked; nothing was changed")
        try:
            ensure_verified(self.path)
            if _exe_kind(self.path) != self.kind:
                raise UpdateError("the download isn't " + ("FrameMedic's installer" if self.kind == "setup"
                                                           else "the FrameMedic app") + "; nothing was changed")
        except BaseException:
            if self.f:
                self.f.close()
            raise
        return self.f

    def __exit__(self, *exc):
        if self.f:
            self.f.close()


def held(path: str, kind: str) -> _Held:
    """with held(download, "app" | "setup") as f: ...  The download stays exactly the published, checked file
    (its digest, kind and signer) until the block ends; f reads it (None where files can't be held)."""
    return _Held(path, kind)


def ensure_verified(path: str) -> None:
    """Right before running or installing a download: still the exact file that was verified, and (once
    releases are code-signed) signed by the same publisher as this copy of FrameMedic."""
    want = _verified.get(path)
    if not want or sha256_file(path) != want:
        raise UpdateError("the downloaded file changed after it was checked; nothing was changed")
    mine = authenticode_signer(current_exe()) if current_exe() else None
    if mine:
        theirs = authenticode_signer(path)
        if theirs != mine:
            raise UpdateError(f"the download isn't signed by the same publisher ({theirs or 'unsigned'}); "
                              "nothing was changed")


def authenticode_signer(path: str | None) -> str | None:
    """The certificate subject of a valid Authenticode signature on `path`, or None if unsigned/invalid."""
    if not path or os.name != "nt":
        return None
    ps = ("$s = Get-AuthenticodeSignature -LiteralPath $env:FM_SIGNED_FILE; "
          "if ($s.Status -eq 'Valid') { $s.SignerCertificate.Subject }")
    try:
        from .proc import system_powershell
        exe = system_powershell()
        r = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           text=True, timeout=60, env={**os.environ, "FM_SIGNED_FILE": path},
                           creationflags=0x08000000)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None


def install_dir() -> str | None:
    """The folder FrameMedic was installed to by its installer, if this copy is that installation."""
    exe = current_exe()
    if not exe or os.name != "nt":
        return None
    import winreg
    key = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}_is1"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (0, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as k:
                    loc, _ = winreg.QueryValueEx(k, "InstallLocation")
            except OSError:
                continue
            if loc and os.path.normcase(os.path.normpath(loc)) == os.path.normcase(os.path.dirname(exe)) \
                    and os.path.basename(exe).lower() == INSTALLED_EXE.lower():
                return loc
    return None


def run_setup(setup_path: str, silent: bool = True, restart_app: bool = True, new_version: str | None = None,
              allow_older: bool = False, allow_same: bool = False) -> None:
    """Start the installer as its own process. Silent mode shows only a progress window; it closes the
    running FrameMedic, upgrades it in place (keeping settings and the scheduled task) and, with
    restart_app, starts the new version. Like a portable update: the installed FrameMedic must be the version
    that's running, and the installer the version offered and newer (unless going back was chosen)."""
    ensure_verified(setup_path)
    if _exe_kind(setup_path) != "setup":
        raise UpdateError("the download isn't FrameMedic's installer; nothing was changed")
    if current_exe():
        installed = _installed_version(current_exe())
        if installed != __version__:
            raise UpdateError(f"the installed FrameMedic is {installed or 'an unknown version'}, not {__version__} "
                              "that is running; nothing was changed")
        candidate = _installed_version(setup_path)
        if not candidate or (new_version and candidate != new_version):
            raise UpdateError(f"the installer is {candidate or 'an unknown version'}, not {new_version or 'a known one'}; "
                              "nothing was changed")
        older = parse_version(candidate) < parse_version(installed)
        same = parse_version(candidate) == parse_version(installed)
        if not allow_older and (older or (same and not allow_same)):
            raise UpdateError(f"{candidate} isn't newer than the installed {installed}; nothing was changed")
    args = [setup_path]
    if silent:
        args += ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]
        if restart_app:
            args.append("/RESTARTAPP=1")
    if allow_older:                 # you chose to go back (made safe first); otherwise Setup itself refuses to put
        args.append("/ALLOWOLDER=1")  # an older version over a newer one, checked right before it writes
    flags = 0x00000008 | 0x00000200               # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    with held(setup_path, "setup"):              # the checked installer is the one started (held until it is)
        subprocess.Popen(args, env=env, creationflags=flags, close_fds=True, cwd=os.path.dirname(setup_path))


def current_exe() -> str | None:
    """The running FrameMedic.exe, or None when running from source."""
    return sys.executable if getattr(sys, "frozen", False) else None


def folder_writable(folder: str) -> bool:
    """Whether this user can create files in folder. The probe is a new file (exclusive create, a name
    nothing else has), so no existing file is ever opened, changed or removed."""
    import tempfile
    try:
        fd, probe = tempfile.mkstemp(prefix=".fm-write-test-", dir=folder)
    except OSError:
        return False
    os.close(fd)
    try:
        os.remove(probe)
    except OSError:
        pass
    return True


def _sha256_of(path: str) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def apply(new_exe: str, current: str, expected_sha: str | None = None, new_version: str | None = None,
          allow_older: bool = False, allow_same: bool = False) -> str:
    """Swap the exe for the new one, in one step. Returns the path the old copy is kept at.

    expected_sha (required): the exe this copy started as (started_sha(), taken at start-up). If the file there
    is no longer that one, another update got there first and nothing is changed. new_version: the version being
    installed; an older one only with allow_older (you chose to go back). One update at a time for this exe, for
    every copy of FrameMedic and every Windows session."""
    if not expected_sha:
        raise UpdateError("couldn't confirm which version is installed, so nothing was changed")
    if new_version and not allow_older and not is_newer(new_version) \
            and not (allow_same and parse_version(new_version) == parse_version(__version__)):
        raise UpdateError(f"{new_version} isn't newer than this version ({__version__}); nothing was changed")
    ensure_verified(new_exe)
    if _exe_kind(new_exe) != "app":
        raise UpdateError("the download isn't the FrameMedic app; nothing was changed")
    with _UpdateLock(current):
        # the build on disk now, from its own version information: it must be the version that's running (so
        # nothing else updated it meanwhile), and the new one must be newer than it unless you chose to go back
        installed = _installed_version(current)
        if installed != __version__:
            raise UpdateError(f"the installed FrameMedic is {installed or 'an unknown version'}, not {__version__} "
                              "that is running; nothing was changed")
        # and the download's own version information: the release it was offered as, and (unless going back was
        # chosen) newer than the installed one
        candidate = _installed_version(new_exe)
        if not candidate or (new_version and candidate != new_version):
            raise UpdateError(f"the download is {candidate or 'an unknown version'}, not {new_version or 'a known one'}; "
                              "nothing was changed")
        older = parse_version(candidate) < parse_version(installed)
        same = parse_version(candidate) == parse_version(installed)
        if not allow_older and (older or (same and not allow_same)):
            raise UpdateError(f"{candidate} isn't newer than the installed {installed}; nothing was changed")
        return _apply(new_exe, current, expected_sha)


def _installed_version(exe: str) -> str:
    """The full version (such as 0.3.0-beta.15) a FrameMedic exe carries in its Windows version information
    (ProductVersion); "" if it can't be read."""
    return _version_text(exe, "ProductVersion")


def _exe_kind(exe: str) -> str:
    """"app" for the FrameMedic app, "setup" for its installer (by their own version information), else ""."""
    desc = _version_text(exe, "FileDescription")
    if desc == "FrameMedic" and _version_text(exe, "OriginalFilename").lower() == "framemedic.exe":
        return "app"
    if desc == "FrameMedic installer":
        return "setup"
    return ""


def _version_text(exe: str, field: str) -> str:
    """One text field of a file's Windows version information (trimmed: Setup pads them); "" if unreadable."""
    try:
        import ctypes
        import ctypes.wintypes as W
        ver = ctypes.WinDLL("version", use_last_error=True)
        ver.GetFileVersionInfoSizeW.argtypes = [W.LPCWSTR, ctypes.c_void_p]
        ver.GetFileVersionInfoSizeW.restype = W.DWORD
        ver.GetFileVersionInfoW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p]
        ver.GetFileVersionInfoW.restype = W.BOOL
        ver.VerQueryValueW.argtypes = [ctypes.c_void_p, W.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                                       ctypes.POINTER(W.UINT)]
        ver.VerQueryValueW.restype = W.BOOL
        size = ver.GetFileVersionInfoSizeW(exe, None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(exe, 0, size, buf):
            return ""
        p, n = ctypes.c_void_p(), W.UINT()
        if not ver.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(p), ctypes.byref(n)) or n.value < 4:
            return ""
        lang, cp = ctypes.cast(p, ctypes.POINTER(W.WORD))[0], ctypes.cast(p, ctypes.POINTER(W.WORD))[1]
        key = f"\\StringFileInfo\\{lang:04x}{cp:04x}\\{field}"
        if not ver.VerQueryValueW(buf, key, ctypes.byref(p), ctypes.byref(n)) or not n.value:
            return ""
        return ctypes.wstring_at(p, n.value).rstrip("\x00").strip()
    except (OSError, AttributeError, ValueError):
        return ""


_STARTED_SHA: dict[str, str] = {}


def started_sha() -> str:
    """The SHA-256 of this copy's exe as it was when first asked. Called first thing at start-up (window, tray
    and command line), so it's the version that's running; "" if it couldn't be read (then nothing installs)."""
    exe = current_exe()
    if not exe:
        return ""
    if exe not in _STARTED_SHA:
        try:
            _STARTED_SHA[exe] = _sha256_of(exe)
        except OSError:
            _STARTED_SHA[exe] = ""
    return _STARTED_SHA[exe]


def _kernel32():
    import ctypes
    import ctypes.wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    k32.CreateFileW.restype = W.HANDLE
    k32.CloseHandle.argtypes = [W.HANDLE]
    k32.CloseHandle.restype = W.BOOL
    k32.SetFileInformationByHandle.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
    k32.SetFileInformationByHandle.restype = W.BOOL
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, W.BOOL, W.LPCWSTR]
    k32.CreateMutexW.restype = W.HANDLE
    k32.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
    k32.WaitForSingleObject.restype = W.DWORD
    k32.ReleaseMutex.argtypes = [W.HANDLE]
    k32.ReleaseMutex.restype = W.BOOL
    k32.GetFileInformationByHandle.argtypes = [W.HANDLE, ctypes.c_void_p]
    k32.GetFileInformationByHandle.restype = W.BOOL
    return k32, W


def _target_key(target: str) -> str:
    """The same for every way of writing the exe's location (another spelling, a junction): the folder's volume
    and file ID, and the exe's name."""
    import ctypes
    name = os.path.basename(target).lower()
    try:
        k32, W = _kernel32()
        h = k32.CreateFileW(os.path.dirname(os.path.abspath(target)), 0x80, 0x7, None, 3, 0x02000000, None)
        if h and h != W.HANDLE(-1).value:
            class _Info(ctypes.Structure):
                _fields_ = [("attr", W.DWORD), ("c", W.FILETIME), ("a", W.FILETIME), ("w", W.FILETIME),
                            ("vol", W.DWORD), ("sizeh", W.DWORD), ("sizel", W.DWORD), ("links", W.DWORD),
                            ("idh", W.DWORD), ("idl", W.DWORD)]
            info = _Info()
            ok = k32.GetFileInformationByHandle(h, ctypes.byref(info))
            k32.CloseHandle(h)
            if ok:
                return f"{info.vol:08x}-{info.idh:08x}{info.idl:08x}-{name}"
    except (OSError, AttributeError):
        pass
    return os.path.normcase(os.path.realpath(target))


class _UpdateLock:
    """Held through a whole portable swap, for that exe: a named Windows mutex from its location, visible to every
    Windows session (Global, falling back to this session's Local), so every copy of FrameMedic updating the
    same exe waits its turn. Raises if another update holds it."""
    def __init__(self, target: str):
        self.target = target
        self.h = None

    def __enter__(self):
        try:
            k32, W = _kernel32()
        except (OSError, AttributeError):
            return self                          # not Windows
        base = "FrameMedic-update-" + hashlib.sha1(_target_key(self.target).encode("utf-8")).hexdigest()
        h = k32.CreateMutexW(None, False, "Global\\" + base)   # every Windows session; no fallback to one session
        if not h:
            raise UpdateError("couldn't make sure no other update is running; nothing was changed")
        r = k32.WaitForSingleObject(h, 0)
        if r not in (0, 0x80):                   # WAIT_OBJECT_0, or WAIT_ABANDONED (a crashed update)
            k32.CloseHandle(h)
            raise UpdateError("another update is in progress; nothing was changed")
        self.h, self.k32 = h, k32
        return self

    def __exit__(self, *a):
        if self.h:
            self.k32.ReleaseMutex(self.h)
            self.k32.CloseHandle(self.h)
            self.h = None


def _identity(path: str):
    """Which file a path names right now (its volume and file ID, size and time), or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _hardlink(existing: str, new_name: str) -> bool:
    """A second name for a file (it may be running). False where the drive can't (FAT, some network drives)."""
    try:
        os.link(existing, new_name)              # fails rather than replace a file at new_name
        return True
    except (OSError, NotImplementedError, AttributeError):
        return False


def _atomic_replace(src: str, dest: str, expect_sha: str | None = None) -> None:
    """Rename src onto dest in one step, even while dest is a running exe (Windows 10 1709 and later, NTFS):
    dest always names either the old or the new file, never nothing. With expect_sha, src is held (nobody can
    change, replace or rename it), its bytes checked through that hold, and that same held file renamed.
    Raises OSError where not supported or the bytes don't match."""
    if expect_sha:
        from . import winfile
        with winfile.Handle(src, winfile.GENERIC_READ | winfile.DELETE, winfile.SHARE_READ) as f:
            if f.sha256() != expect_sha:
                raise OSError(0, "the new version changed after it was checked")
            f.rename(dest, replace=True)
        return
    import ctypes
    k32, W = _kernel32()
    h = k32.CreateFileW(src, 0x00010000 | 0x80000000, 0x7, None, 3, 0, None)   # DELETE|GENERIC_READ, OPEN_EXISTING
    if not h or h == W.HANDLE(-1).value:
        raise OSError(ctypes.get_last_error(), "couldn't open the new version to put it in place")
    name = os.path.abspath(dest)
    units = len(name.encode("utf-16-le")) // 2   # UTF-16 code units (a character outside the BMP takes two)

    class _RenameInfo(ctypes.Structure):
        _fields_ = [("Flags", W.DWORD), ("RootDirectory", W.HANDLE), ("FileNameLength", W.DWORD),
                    ("FileName", ctypes.c_wchar * (units + 1))]
    info = _RenameInfo(0x1 | 0x2, None, units * 2, name)   # REPLACE_IF_EXISTS | POSIX_SEMANTICS; length in bytes
    try:
        if not k32.SetFileInformationByHandle(h, 22, ctypes.byref(info), ctypes.sizeof(info)):   # FileRenameInfoEx
            raise OSError(ctypes.get_last_error(), "Windows couldn't replace the exe in one step")
    finally:
        k32.CloseHandle(h)


def _apply(new_exe: str, current: str, expected_sha: str) -> str:
    folder = os.path.dirname(current)
    base = os.path.join(folder, os.path.splitext(os.path.basename(current))[0])
    old = base + ".old.exe"
    n = 0
    while os.path.exists(old):                   # never overwrite or delete a file that's already there
        n += 1
        old = f"{base}.old-{int(time.time())}-{n}.exe"
    new_sha = _verified.get(new_exe) or ""         # the published digest the download was checked against
    if not new_sha:
        raise UpdateError("the download wasn't checked; nothing was changed")
    if _sha256_of(current) != expected_sha:      # another update got there first: nothing to do, download kept
        raise UpdateError("FrameMedic was changed by another update; nothing was changed")
    ident = _identity(current)                   # the very file that was checked: volume, file ID, size, time
    # 1. the complete new version is put beside the exe first (a rename, or across drives a copy into a new
    #    file) and checked; until then the exe you start is untouched, whatever happens
    staged = f"{base}.update-{os.getpid()}-{int(time.time())}.exe"
    _place_new(new_exe, staged, keep_src=True)
    staged_ident = _identity(staged)             # the staged copy this made: only it is ever removed

    def give_back():
        """The checked copy goes back where the download was (kept for another try); a copy across drives (the
        download is still there) is removed."""
        if os.path.exists(new_exe):
            _remove_own(staged, staged_ident)
            return
        try:
            os.rename(staged, new_exe)
        except OSError:
            pass                                 # kept where it is rather than lose the verified copy
    if _sha256_of(staged) != new_sha:            # (checked again through a hold right before it's put in place)
        give_back()
        raise OSError("the copied update didn't match the verified download")
    try:
        # 2. still the exe this copy started as, now that the copy is ready
        if _sha256_of(current) != expected_sha:
            raise UpdateError("FrameMedic was changed by another update; nothing was changed")
        # 3. the backup is recorded before anything moves (no record, no swap), so the next start can remove it
        #    once the new version is in place, and only if it's still this backup
        _update_state(lambda st: st.__setitem__("backups", [b for b in (st.get("backups") or [])
                                                            if isinstance(b, dict)]
                                                + [{"path": old, "for": current, "sha": new_sha,
                                                    "old_sha": expected_sha}]), strict=True)
    except BaseException:
        give_back()
        raise
    # 4. the old exe gets a second name (the backup), then the new one replaces it in one step, so the exe you
    #    start is always a complete one, even if this is interrupted. Where the drive or Windows can't do that
    #    (FAT32, some network drives, Windows before 10 1709), nothing is changed: use Save to Downloads.
    linked = _hardlink(current, old)
    if not linked or _identity(old) != ident:
        # the second name isn't certainly the checked exe (it changed, or someone put a file there): left alone
        give_back()
        raise PublishError("this folder can't be updated in place (its drive can't keep a second name for the exe); "
                           "nothing was changed. Use Save to Downloads and replace the exe by hand")
    try:                                         # which file the backup is: only that file is ever removed later
        _update_state(lambda st: [b.__setitem__("ident", list(ident)) for b in (st.get("backups") or [])
                                  if isinstance(b, dict) and b.get("path") == old], strict=True)
    except Exception:                            # noqa: BLE001 - no record of it: it's simply never removed
        pass
    if _identity(current) != ident:              # something took its place since it was checked: nothing changes
        _remove_own(old, ident)
        give_back()
        raise UpdateError("FrameMedic's exe was changed during the update; nothing was changed")
    try:
        _atomic_replace(staged, current, expect_sha=new_sha)   # the verified bytes, held through the rename
    except OSError as e:
        _remove_own(old, ident)                  # only the second name this made; the exe itself is unchanged
        give_back()
        raise PublishError(f"Windows couldn't replace the exe in one step ({e}); nothing was changed. Use Save to "
                           "Downloads and replace the exe by hand") from None
    if os.path.exists(new_exe):                  # copied across drives: the download is no longer needed
        try:
            os.remove(new_exe)
        except OSError:
            pass
    return old


def _remove_own(path: str, ident) -> None:
    """Remove path only if it's still the very file with this identity (checked and removed through one handle;
    a link is never followed)."""
    if os.name == "nt":
        from . import winfile
        winfile.delete_if_same(path, ident)
    elif _identity(path) == ident:
        try:
            os.remove(path)
        except OSError:
            pass


def _place_new(src: str, dest: str, keep_src: bool = False) -> None:
    """Put the downloaded exe at dest without ever replacing a file that's there: a rename on the same drive,
    otherwise a copy into a new file (exclusive create) and then the download is removed."""
    try:
        os.rename(src, dest)                     # same drive: fails rather than replace a file at dest
        return
    except FileExistsError:
        raise
    except OSError:
        pass                                     # another drive: copy into a new file instead
    created = False
    try:
        with open(src, "rb") as fi, open(dest, "xb") as fo:
            created = True
            shutil.copyfileobj(fi, fo, 1 << 20)
    except BaseException:
        if created:                              # only the partial file this made
            try:
                os.remove(dest)
            except OSError:
                pass
        raise
    try:
        shutil.copystat(src, dest)
    except OSError:
        pass
    if not keep_src:
        os.remove(src)


def relaunch(exe: str) -> None:
    """Start the (new) exe as a fresh, independent process."""
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"    # don't inherit this instance's unpacked files
    flags = 0x00000008 | 0x00000200               # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([exe], env=env, creationflags=flags, close_fds=True, cwd=os.path.dirname(exe))


def cleanup_after_update() -> None:
    """On start: remove the previous version's renamed exe and finished downloads."""
    exe = current_exe()
    left = []
    for b in load_state().get("backups") or []:  # only the copies this updater set aside itself
        if not isinstance(b, dict) or not isinstance(b.get("path"), str):
            continue
        p, target, sha = b["path"], b.get("for"), b.get("sha")
        if not os.path.exists(p):
            continue
        # remove it only once the new version is in place (the file it was swapped out for is the exact
        # verified download), and only if the file there is still the backup this updater made
        installed = isinstance(target, str) and os.path.exists(target) and sha and _sha256_of(target) == sha
        ident = _identity(p)
        ours = bool(b.get("old_sha")) and isinstance(b.get("ident"), list) and ident is not None \
            and list(ident) == b["ident"] and _sha256_of(p) == b.get("old_sha")   # the very file it set aside
        if p == exe or not installed or not ours:
            left.append(b)
            continue
        _remove_own(p, tuple(b["ident"]))        # through a handle that's that very file
        if os.path.exists(p):
            left.append(b)
    _save_state(backups=left)
    d = os.path.join(paths.home(), "updates")
    own = re.compile(r"FrameMedic(-Setup)?-[\w.\-]+\.exe(\.part)?", re.I)

    def is_link(p):
        return os.path.islink(p) or (hasattr(os.path, "isjunction") and os.path.isjunction(p))
    if os.path.isdir(d) and not is_link(d):
        for name in os.listdir(d):
            p = os.path.join(d, name)
            try:
                if os.path.isdir(p):
                    # a download folder FrameMedic made, left alone for an hour (an update may be waiting in it):
                    # its own downloads are removed one by one, and the folder only if that leaves it empty
                    entries = os.listdir(p) if name.startswith("update-") and not is_link(p) else None
                    if entries is not None and time.time() - os.path.getmtime(p) > 3600 and all(
                            own.fullmatch(n) and os.path.isfile(os.path.join(p, n)) and not is_link(os.path.join(p, n))
                            for n in entries):       # anything else in it: not FrameMedic's folder, left alone
                        for n in entries:
                            os.remove(os.path.join(p, n))
                        os.rmdir(p)
                elif own.fullmatch(name) and not is_link(p):
                    os.remove(p)
            except OSError:
                pass


# ---- small state file: last check time, version the user chose to skip
def _state_path() -> str:
    return os.path.join(paths.sub("state"), "update.json")


def load_state() -> dict:
    try:
        with open(_state_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


_STATE_LOCK = threading.RLock()


class _StateFileLock:
    """Only one FrameMedic process changes the update state at a time (the window, the tray, the command
    line). Windows byte-range lock on a file kept beside it; nothing is ever deleted to take or free it."""
    def __enter__(self):
        self.f = None
        try:
            import msvcrt
            self.f = open(_state_path() + ".lock", "a+b")
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_LOCK, 1)     # waits up to about 10 s
        except ImportError:                      # not Windows: the thread lock alone
            self.f = None
        except OSError:
            if self.f:
                self.f.close()
            self.f = None
            raise                                # never written without the lock
        return self

    def __exit__(self, *a):
        if self.f:
            try:
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            except (ImportError, OSError):
                pass
            self.f.close()


def _update_state(change, strict: bool = False) -> bool:
    """Read, change and write the update state as one step: the latest saved state is read under the lock
    (so a background check can never write an older copy over your Skip), and the new state replaces the
    file in one move. With strict, a failure to save is raised."""
    with _STATE_LOCK:
        try:
            flock = _StateFileLock().__enter__()
        except OSError:
            if strict:
                raise
            return False                         # skipped rather than risk writing over another change
        try:
            return _write_state(change, strict)
        finally:
            flock.__exit__(None, None, None)


def _write_state(change, strict: bool) -> bool:
    """Under both locks: the latest state, changed, written to a temporary file and moved into place."""
    st = load_state()
    change(st)
    path = _state_path()
    tmp = f"{path}.{os.getpid()}-{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        if strict:
            raise
        return False


def _save_state(**kw) -> None:
    _update_state(lambda st: st.update(kw))


def skip_version(version: str) -> None:
    """Raises OSError if the choice couldn't be saved (so it's never silently lost)."""
    _update_state(lambda st: st.update(skipped=version), strict=True)


def due_for_check(hours: float = 20) -> bool:
    return time.time() - load_state().get("last_check", 0) > hours * 3600


# ---- when to check, and whether to install by itself
START_CHECK_MIN_GAP_HOURS = 1.0      # a start-up right after another doesn't ask GitHub again


def check_due(at_start: bool, every_hours, last_check: float | None = None, now_ts: float | None = None) -> bool:
    """Time for an update check: at start-up (unless one ran within the last hour), and then every
    `every_hours` (24 by default, 1 at least) while FrameMedic runs."""
    last = load_state().get("last_check", 0) if last_check is None else last_check
    gap = (time.time() if now_ts is None else now_ts) - (last or 0)
    if at_start:
        return gap >= START_CHECK_MIN_GAP_HOURS * 3600
    try:
        hours = max(1.0, float(every_hours))
    except (TypeError, ValueError):
        hours = 24.0
    return gap >= hours * 3600


def install_mode() -> str:
    """How this copy updates: "setup" (installed with the installer), "exe" (portable), "" (from source)."""
    exe = current_exe()
    if not exe:
        return ""
    return "setup" if install_dir() else "exe"


def installed_for_all_users() -> bool:
    """This copy was installed by the installer for all users (registered under HKEY_LOCAL_MACHINE)."""
    exe = current_exe()
    if not exe or os.name != "nt":
        return False
    import winreg
    key = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}_is1"
    for view in (0, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | view) as k:
                loc, _ = winreg.QueryValueEx(k, "InstallLocation")
        except OSError:
            continue
        if loc and os.path.normcase(os.path.normpath(loc)) == os.path.normcase(os.path.dirname(exe)) \
                and os.path.basename(exe).lower() == INSTALLED_EXE.lower():
            return True
    return False


def needs_admin(mode: str) -> bool:
    """Installing would need Windows' admin approval: an installation for all users, or a copy in a folder
    this user can't write."""
    exe = current_exe()
    if not exe:
        return False
    if mode == "setup" and installed_for_all_users():
        return True
    return not folder_writable(os.path.dirname(exe))


AUTO_FAILURE_WAIT_HOURS = 24


def record_auto_failure(version: str, why: str) -> None:
    _save_state(auto_failed={"version": version, "at": time.time(), "why": str(why)[:300]})


def record_auto_attempt(version: str) -> None:
    """Written before an automatic install starts: if it doesn't finish (the installer fails after this copy
    has closed, or the swap is interrupted), the next start sees a failed attempt and waits a day. Once the
    version is installed the record no longer matters (that version isn't newer). Raises OSError if it can't
    be saved: then nothing is installed."""
    _update_state(lambda st: st.update(auto_failed={"version": version, "at": time.time(),
                                                    "why": "the automatic install was started but not confirmed"}),
                  strict=True)


def auto_failure_notice() -> str:
    """Text for the Dashboard when an automatic install of a still-newer version failed in the last day."""
    f = load_state().get("auto_failed")
    if not isinstance(f, dict) or not f.get("version"):
        return ""
    if not auto_failed_recently(f["version"]) or not is_newer(f["version"], __version__):
        return ""
    return (f"FrameMedic couldn't update itself to {f['version']} ({f.get('why') or 'no reason given'}). "
            f"It tries again after a day; press Update on the About page to install it now.")


def auto_failed_recently(version: str, now_ts: float | None = None) -> bool:
    f = load_state().get("auto_failed")
    if not isinstance(f, dict) or f.get("version") != version:
        return False
    return ((time.time() if now_ts is None else now_ts) - float(f.get("at") or 0)) < AUTO_FAILURE_WAIT_HOURS * 3600


def auto_install_decision(s: dict, info: dict | None, *, scan_running: bool, mode: str, admin: bool,
                          declined: str = "") -> tuple[str, str]:
    """What automatic updating should do now: ("install", why), ("wait", why) to try again later,
    ("notify", why) to only offer it, or ("none", why). Never a skipped, superseded, older or (with betas off)
    beta version; never during a scan; never one that needs an admin prompt; never one you said Not now to
    this session; and not again for a day after an automatic install of that version failed."""
    up = (s or {}).get("updates") or {}
    if not info or not info.get("version"):
        return "none", "no update"
    v = info["version"]
    if not up.get("auto_install"):
        return "none", "automatic install is off"
    if v in SUPERSEDED or not is_newer(v):
        return "none", "not a newer release"
    if (info.get("prerelease") or "-" in str(info.get("version") or "")) and not up.get("include_betas"):
        return "none", "a beta, and betas are off"
    if load_state().get("skipped") == v:
        return "none", "you skipped this version"
    if declined == v:
        return "none", "you chose Not now"
    if auto_failed_recently(v):
        return "notify", "an automatic install of this version failed recently"
    if not mode:
        return "none", "running from source"
    if mode == "setup" and not info.get("setup_url"):
        return "notify", "this release has no installer"
    if admin:
        return "notify", "installing needs admin approval"
    if scan_running:
        return "wait", "a scan is running"
    return "install", mode

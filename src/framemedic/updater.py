"""In-app updates from the project's GitHub releases.

Flow: check the latest release -> download the installer (an installed copy) or the portable exe, and its
.sha256 -> verify the checksum, kind, signer and version -> an installed copy runs the installer, which updates
it in place; a portable copy saves the new exe to Downloads for you to swap in (it never replaces itself).
Only https://github.com/<repo>/releases/download/<tag>/<that file's own name> addresses are accepted."""
from __future__ import annotations

import hashlib
import json
import os
import re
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


# the first published version that keeps each saved key tied to its own address (a portable copy never goes
# back further: an older one could read another copy's keys)
KEYS_APART_FROM = "0.3.0-beta.14"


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


def save_verified_copy(path: str, version: str, kind: str = "app", folder: str | None = None) -> str:
    """Save a checked download to folder (your Downloads folder unless given) as FrameMedic-<version>.exe (or
    "... (2).exe": never over a file that's there). It's held while it's checked (its digest, kind and signer)
    and copied through that hold, so the copy is exactly the checked file. Returns the copy's path."""
    folder = folder or os.path.join(os.path.expanduser("~"), "Downloads")
    os.makedirs(folder, exist_ok=True)
    with held(path, kind) as f:
        v = _installed_version(path)
        if os.name == "nt" and v != version:
            raise UpdateError(f"the download is {v or 'an unknown version'}, not {version}")
        stem = f"FrameMedic-{version}" if kind == "app" else f"FrameMedic-Setup-{version}"
        if os.name == "nt" and f is not None:
            return _save_through_handle(f, folder, stem)
        import secrets as _secrets
        tmp = os.path.join(folder, f".{stem}.{_secrets.token_hex(6)}.partial")
        out = open(tmp, "xb")                     # a new file of its own (never one that's there)
        st = os.fstat(out.fileno())
        ident = (st.st_dev, st.st_ino, st.st_size)
        try:
            with out:
                if f is not None:
                    for b in f.chunks():
                        out.write(b)
                else:
                    with open(path, "rb") as src:
                        for b in iter(lambda: src.read(1 << 20), b""):
                            out.write(b)
                out.flush()
                os.fsync(out.fileno())
            for n in range(1, 1000):              # then its final name, never over a file that's there
                dest = os.path.join(folder, f"{stem}.exe" if n == 1 else f"{stem} ({n}).exe")
                try:
                    os.rename(tmp, dest)
                    return dest
                except FileExistsError:
                    continue
            raise UpdateError("no free file name in that folder")
        except BaseException:
            _remove_written(tmp, ident)           # only the file this created, checked through a handle
            raise


def _save_through_handle(src, folder: str, stem: str) -> str:
    """Windows: the copy is a new file held from its creation (nobody else can write to, rename or delete it),
    written from the held download, and given its final name through the same hold, never over a file; if
    anything fails, exactly that file is deleted through the hold."""
    import secrets as _secrets
    from . import winfile
    tmp = os.path.join(folder, f".{stem}.{_secrets.token_hex(6)}.partial")
    out = winfile.Handle(tmp, winfile.GENERIC_READ | winfile.GENERIC_WRITE | winfile.DELETE, winfile.SHARE_READ,
                         create_new=True)
    try:
        for b in src.chunks():
            out.write(b)
        out.flush()
        for n in range(1, 1000):
            dest = os.path.join(folder, f"{stem}.exe" if n == 1 else f"{stem} ({n}).exe")
            try:
                out.rename(dest, replace=False)
                return dest
            except OSError as e:
                if e.errno in (80, 183):          # a file of that name is there: the next free name
                    continue
                raise
        raise UpdateError("no free file name in that folder")
    except BaseException:
        try:
            out.delete()                          # exactly the file this created
        except OSError:
            pass
        raise
    finally:
        out.close()


def _remove_written(path: str, ident) -> None:
    """Remove a file this process created (its volume and file ID when created), never another file that has
    since taken its name."""
    if os.name == "nt":
        from . import winfile
        try:
            st = os.stat(path, follow_symlinks=False)
        except OSError:
            return
        winfile.delete_if_same(path, (ident[0], ident[1], st.st_size))
    else:
        try:
            st = os.stat(path, follow_symlinks=False)
            if (st.st_dev, st.st_ino) == tuple(ident[:2]):
                os.remove(path)
        except OSError:
            pass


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
        from . import proc as _proc                  # (normal priorities: not a scheduled run's background mode)
        _proc.set_priorities(subprocess.Popen(args, env=env, creationflags=flags, close_fds=True,
                                              cwd=os.path.dirname(setup_path)))


def current_exe() -> str | None:
    """The running FrameMedic.exe, or None when running from source."""
    return sys.executable if getattr(sys, "frozen", False) else None


def _sha256_of(path: str) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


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




def _identity(path: str):
    """Which file a path names right now (its volume and file ID, size and time), or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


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


def relaunch(exe: str) -> None:
    """Start the (new) exe as a fresh, independent process."""
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"    # don't inherit this instance's unpacked files
    flags = 0x00000008 | 0x00000200               # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    from . import proc as _proc
    _proc.set_priorities(subprocess.Popen([exe], env=env, creationflags=flags, close_fds=True,
                                          cwd=os.path.dirname(exe)))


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
    return mode == "setup" and installed_for_all_users()   # a portable copy is updated by hand: never needs it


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
    if mode != "setup":
        return "notify", "a portable copy is updated by hand (the update is saved to Downloads)"
    if mode == "setup" and not info.get("setup_url"):
        return "notify", "this release has no installer"
    if admin:
        return "notify", "installing needs admin approval"
    if scan_running:
        return "wait", "a scan is running"
    return "install", mode

"""Running external tools (ffmpeg, ffprobe, smartctl, powershell) quietly and at low priority."""
from __future__ import annotations

import ctypes
import glob
import os
import shutil
import subprocess
import threading
import time

IDLE_PRIORITY_CLASS = 0x00000040
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
CREATE_NO_WINDOW = 0x08000000
PROCESS_MODE_BACKGROUND_BEGIN = 0x00100000

# "below_normal" by default: "idle" only runs when the CPU is otherwise completely free, which
# makes checks several times slower when Plex runs background jobs; below_normal still yields to it.
_child_priority = BELOW_NORMAL_PRIORITY_CLASS


def set_priority(name: str) -> None:
    global _child_priority
    _child_priority = IDLE_PRIORITY_CLASS if name == "idle" else BELOW_NORMAL_PRIORITY_CLASS


def lower_own_priority() -> None:
    """Background mode for this process (low CPU, I/O and memory priority). Headless runs only."""
    if os.name != "nt":
        return
    try:
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), PROCESS_MODE_BACKGROUND_BEGIN)
    except Exception:
        pass


def _lower_child_io(proc: subprocess.Popen) -> None:
    if os.name != "nt":
        return
    try:
        prio = ctypes.c_ulong(1)  # IoPriorityLow
        ctypes.windll.ntdll.NtSetInformationProcess(ctypes.c_void_p(int(proc._handle)), 33,
                                                    ctypes.byref(prio), ctypes.sizeof(prio))
    except Exception:
        pass


class Aborted(Exception):
    """The run was told to stop now; whatever this tool was doing is discarded (never recorded)."""


# Set by the engine when in-flight checks must be abandoned (end of active hours + grace, or
# "Stop now"). Checks interrupted this way raise Aborted and their file stays unchecked.
ABORT = threading.Event()


def run_tool(cmd: list[str], timeout: float, low_priority: bool = True,
             abortable: bool = True) -> tuple[int, str, str, bool]:
    """Returns (returncode, stdout, stderr, timed_out). Never opens a console window.
    Raises Aborted if ABORT is set while it runs (only when abortable)."""
    if abortable and ABORT.is_set():
        raise Aborted()
    flags = 0
    if os.name == "nt":
        flags = CREATE_NO_WINDOW | (_child_priority if low_priority else 0)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, creationflags=flags)
    if low_priority:
        _lower_child_io(proc)
    deadline = time.monotonic() + timeout
    timed_out = False
    while True:
        try:
            out, err = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if abortable and ABORT.is_set():
                proc.kill()
                proc.communicate()
                raise Aborted()
            if time.monotonic() >= deadline:
                proc.kill()
                out, err = proc.communicate()
                timed_out = True
                break
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), timed_out


# ---------------------------------------------------------------------------- finding tools

def _candidates(exe: str) -> list[str]:
    """Places a Windows user commonly has ffmpeg/smartctl, besides PATH."""
    la = os.environ.get("LOCALAPPDATA", "")
    pf = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")]
    home = os.path.expanduser("~")
    c = [
        os.path.join(la, "Microsoft", "WinGet", "Links", exe),
        os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "chocolatey", "bin", exe),
        os.path.join(home, "scoop", "shims", exe),
        os.path.join(home, "bin", exe),
        os.path.join("C:\\", "ffmpeg", "bin", exe),
    ]
    for p in pf:
        if p:
            c += [os.path.join(p, "ffmpeg", "bin", exe), os.path.join(p, "smartmontools", "bin", exe)]
    c += glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages", "*", "*", "bin", exe))
    return c


APP_MUTEX = "FrameMedicApp"     # the installer waits while this exists (see installer/FrameMedic.iss)
_mutex_handle = None


def hold_app_mutex() -> None:
    """Announce that FrameMedic is running, for the installer/uninstaller. Held until the process exits."""
    global _mutex_handle
    if os.name != "nt" or _mutex_handle:
        return
    try:
        _mutex_handle = ctypes.windll.kernel32.CreateMutexW(None, False, APP_MUTEX)
    except Exception:
        pass


TOOLS = ("ffmpeg", "ffprobe", "smartctl")


def _exe(name: str) -> str:
    return name + (".exe" if os.name == "nt" else "")


def resolve_configured(name: str, configured: str) -> str:
    """A path the user typed: the exe itself, or a folder holding it (also its 'bin' subfolder).
    Returns the exe path, or "" if it isn't there."""
    if not configured:
        return ""
    p = os.path.expandvars(os.path.expanduser(configured.strip().strip('"')))
    if os.path.isfile(p):
        return p
    if os.path.isdir(p):
        for c in (os.path.join(p, _exe(name)), os.path.join(p, "bin", _exe(name))):
            if os.path.isfile(c):
                return c
    return ""


def auto_find(name: str) -> str:
    exe = _exe(name)
    hit = shutil.which(exe)
    if hit:
        return hit
    for c in _candidates(exe):
        if c and os.path.isfile(c):
            return c
    return ""


def find_tool(name: str, configured: str = "") -> str:
    """Path to ffmpeg / ffprobe / smartctl, or "" if not found. A working configured location wins;
    otherwise it's found automatically (PATH and common install folders)."""
    return resolve_configured(name, configured) or auto_find(name)


def find_tools(tools_cfg: dict) -> dict[str, str]:
    return {n: find_tool(n, tools_cfg.get(n, "")) for n in TOOLS}


def tool_version(path: str) -> str:
    """First line of the tool's version output, or "" if it doesn't run."""
    if not path:
        return ""
    try:
        args = [path, "--version"] if "smartctl" in os.path.basename(path).lower() else [path, "-version"]
        rc, out, err, _ = run_tool(args, 20, low_priority=False, abortable=False)
        first = (out or err).splitlines()[0] if (out or err) else ""
        return first[:120] if rc == 0 or first else ""
    except OSError:
        return ""


def tool_report(tools_cfg: dict, check_versions: bool = True) -> dict[str, dict]:
    """Per tool: where it's taken from and whether it works.
    source: 'custom' (your location), 'auto' (found automatically) or 'missing';
    custom_problem: set when you entered a location that doesn't work."""
    out = {}
    for n in TOOLS:
        configured = (tools_cfg.get(n) or "").strip()
        custom = resolve_configured(n, configured)
        path = custom or auto_find(n)
        version = tool_version(path) if (path and check_versions) else ""
        problem = ""
        if configured and not custom:
            problem = f"{configured} doesn't contain {_exe(n)}"
        elif custom and check_versions and not version:
            problem = f"{custom} didn't run"
        out[n] = {"path": path if (not check_versions or version or not path) else "",
                  "source": "custom" if custom else ("auto" if path else "missing"),
                  "configured": configured, "version": version, "custom_problem": problem}
        if out[n]["path"] == "" and path and check_versions and not version:
            out[n]["source"] = "missing"
    return out


def sibling(path: str, name: str) -> str:
    """The other FFmpeg tool next to a picked one (ffmpeg.exe <-> ffprobe.exe), or ""."""
    c = os.path.join(os.path.dirname(path), _exe(name))
    return c if os.path.isfile(c) else ""

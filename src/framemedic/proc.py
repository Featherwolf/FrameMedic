"""Running external tools (ffmpeg, ffprobe, smartctl, powershell) quietly and at low priority."""
from __future__ import annotations

import ctypes
import glob
import os
import shutil
import subprocess
import tempfile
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
    """Background mode for this process (very low disk and memory priority). Headless runs only. Every program
    it starts would inherit it: each is given its own priorities (set_priorities), the window included."""
    if os.name != "nt":
        return
    try:
        # (this process given as a pointer-sized value: as a plain int, 64-bit Windows got a wrong handle and the
        # call failed without a word before 0.4.0)
        ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1), PROCESS_MODE_BACKGROUND_BEGIN)
    except Exception:
        pass


def set_priorities(target=None, io: int = 2, memory: int = 5) -> None:
    """A process's disk priority (0 very low, 1 low, 2 normal) and memory priority (5 normal): this process when
    target is None, else a started program (subprocess.Popen). A program started by a run in background mode
    inherits it otherwise, whatever it is (the window, the installer, a tool)."""
    if os.name != "nt":
        return
    try:
        h = ctypes.c_void_p(-1) if target is None else ctypes.c_void_p(int(target._handle))
        prio = ctypes.c_ulong(io)
        ctypes.windll.ntdll.NtSetInformationProcess(h, 33, ctypes.byref(prio), ctypes.sizeof(prio))
        mem = ctypes.c_ulong(memory)                    # MEMORY_PRIORITY_INFORMATION
        ctypes.windll.kernel32.SetProcessInformation(h, 0, ctypes.byref(mem), ctypes.sizeof(mem))
    except Exception:
        pass


def _lower_child_io(proc: subprocess.Popen) -> None:
    set_priorities(proc, io=1)                          # (low disk priority, normal memory priority)


class Aborted(Exception):
    """The run was told to stop now; whatever this tool was doing is discarded (never recorded)."""


# Set by the engine when in-flight checks must be abandoned (end of active hours + grace, or
# "Stop now"). Checks interrupted this way raise Aborted and their file stays unchecked.
ABORT = threading.Event()


FLOODED = "[framemedic] stopped early: too many messages"


def run_tool(cmd: list[str], timeout: float, low_priority: bool = True,
             abortable: bool = True, max_err: int | None = None, stop=None) -> tuple[int, str, str, bool]:
    """Returns (returncode, stdout, stderr, timed_out). Never opens a console window.
    Raises Aborted if ABORT is set while it runs (only when abortable), or once stop() says so.
    With max_err, the tool is stopped once its messages pass that many bytes (it's then reported as timed
    out, with FLOODED as its last message line): a decoder failing on every packet can otherwise write
    gigabytes of messages."""
    if abortable and ABORT.is_set() or stop is not None and stop():
        raise Aborted()
    if not cmd or not os.path.isabs(str(cmd[0])):
        raise FileNotFoundError(f"a tool is only started from its full path, not {cmd[0] if cmd else 'nothing'}")
    if os.name == "nt" and not str(cmd[0]).lower().endswith(".exe"):
        # a .cmd/.bat would be run by the command shell, which reads a file name's & | ^ as commands
        raise FileNotFoundError(f"a tool must be a program (.exe), not {os.path.basename(str(cmd[0]))}")
    flags = 0
    if os.name == "nt":
        flags = CREATE_NO_WINDOW | (_child_priority if low_priority else 0)
    errfile = tempfile.TemporaryFile() if max_err else None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errfile or subprocess.PIPE,
                                stdin=subprocess.DEVNULL, creationflags=flags)
        if low_priority:
            _lower_child_io(proc)
        else:
            set_priorities(proc, io=2)                  # (not the background mode a scheduled run is in)
        deadline = time.monotonic() + timeout
        timed_out = flooded = False
        while True:
            try:
                out, err = proc.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if abortable and ABORT.is_set() or stop is not None and stop():
                    proc.kill()
                    proc.communicate()
                    raise Aborted()
                flooded = bool(errfile) and os.fstat(errfile.fileno()).st_size > max_err
                if flooded or time.monotonic() >= deadline:
                    proc.kill()
                    out, err = proc.communicate()
                    timed_out = True
                    break
        if errfile:
            errfile.seek(0)
            err = errfile.read(max_err + 1)
            if flooded or len(err) > max_err:
                timed_out = True
                err = err[:max_err]
                err = err[:err.rfind(b"\n") + 1] + FLOODED.encode() + b"\n"
    finally:
        if errfile:
            errfile.close()
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"), timed_out


def is_admin() -> bool:
    """Does this process run with administrator rights?"""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                       # noqa: BLE001
        return False


# ---------------------------------------------------------------------------- finding tools

def system_powershell() -> str:
    """Windows PowerShell from Windows' own system folder (asked of Windows, not of the environment)."""
    if os.name != "nt":
        return "powershell"
    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260)
    system = buf.value if 0 < n < 260 else os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    return os.path.join(system, "WindowsPowerShell", "v1.0", "powershell.exe")


def _candidates(exe: str) -> list[str]:
    """Places a Windows user commonly has ffmpeg/smartctl, besides PATH."""
    la = os.environ.get("LOCALAPPDATA", "")
    pf = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")]
    home = os.path.expanduser("~")
    # a folder that's missing or isn't a full path would make a relative candidate (the current folder): skipped
    la = la if la and os.path.isabs(la) else ""
    home = home if home and os.path.isabs(home) else ""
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
    return [x for x in c if x and os.path.isabs(x)]


APP_MUTEX = "FrameMedicApp"     # the installer waits while this exists (see installer/FrameMedic.iss)
_mutex_handle = None


GUI_MUTEX = "FrameMedicWindow"   # held while the FrameMedic window (the GUI) is open
_gui_mutex = None


def hold_gui_mutex() -> None:
    global _gui_mutex
    if os.name != "nt" or _gui_mutex:
        return
    try:
        _gui_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, GUI_MUTEX)
    except Exception:
        pass


def gui_running() -> bool:
    """Is the FrameMedic window open (in this Windows session)?"""
    if os.name != "nt":
        return False
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenMutexW(0x00100000, False, GUI_MUTEX)      # SYNCHRONIZE
        if h:
            k32.CloseHandle(h)
            return True
    except Exception:
        pass
    return False


class WindowInstance:
    """One FrameMedic window per user and data folder. The first window owns a named Windows event; starting
    FrameMedic again sets that event (so the open window comes forward) and exits."""

    def __init__(self, handle):
        self.h = handle

    def show_requested(self) -> bool:
        if not self.h:
            return False
        return ctypes.windll.kernel32.WaitForSingleObject(self.h, 0) == 0     # WAIT_OBJECT_0 (auto-reset)


def _instance_event_name() -> str:
    import getpass
    import hashlib
    from . import paths
    key = hashlib.sha1(os.path.normcase(paths.home()).encode()).hexdigest()[:10]
    return f"Local\\FrameMedicWindow-{getpass.getuser()}-{key}"


def claim_window() -> "WindowInstance | None":
    """WindowInstance for the first window; None (after asking the open one to come forward) otherwise."""
    if os.name != "nt":
        return WindowInstance(None)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateEventW.restype = ctypes.c_void_p
    k32.SetEvent.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k32.CreateEventW(None, False, False, _instance_event_name())        # auto-reset, not signalled
    if not h:
        return WindowInstance(None)
    if ctypes.get_last_error() == 183:          # ERROR_ALREADY_EXISTS: a window is open already
        k32.SetEvent(h)
        k32.CloseHandle(h)
        return None
    ctypes.windll.kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    return WindowInstance(h)


def pid_alive(pid) -> bool:
    """Is a process with this ID running? False when it has certainly ended or the ID isn't usable; True when
    Windows can't say (access denied)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() != 87             # 87: no such process
    code = ctypes.c_ulong()
    ok = k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
    k32.CloseHandle(ctypes.c_void_p(h))
    return not ok or code.value == 259                   # STILL_ACTIVE


def process_started(pid) -> float | None:
    """When the process with this ID started (seconds since 1970), or None if Windows can't say."""
    if os.name != "nt" or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        ft = [ctypes.c_ulonglong() for _ in range(4)]    # creation, exit, kernel, user (FILETIME)
        if not k32.GetProcessTimes(ctypes.c_void_p(h), *[ctypes.byref(x) for x in ft]):
            return None
        return ft[0].value / 1e7 - 11644473600            # 100-ns ticks since 1601 -> Unix time
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))


def interactive_desktop() -> bool:
    """True when this process can show things on the user's desktop (a normal log-on session). False for a
    task that runs while nobody is logged in: creating windows there must be avoided."""
    if os.name != "nt":
        return False
    try:
        from ctypes import wintypes

        class USEROBJECTFLAGS(ctypes.Structure):
            _fields_ = [("fInherit", wintypes.BOOL), ("fReserved", wintypes.BOOL), ("dwFlags", wintypes.DWORD)]
        u32 = ctypes.windll.user32
        u32.GetProcessWindowStation.restype = wintypes.HANDLE
        u32.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                  ctypes.POINTER(wintypes.DWORD)]
        ws = u32.GetProcessWindowStation()
        f, n = USEROBJECTFLAGS(), wintypes.DWORD()
        if not ws or not u32.GetUserObjectInformationW(ws, 1, ctypes.byref(f), ctypes.sizeof(f), ctypes.byref(n)):
            return False
        return bool(f.dwFlags & 0x0001)                     # WSF_VISIBLE
    except Exception:
        return False


def hold_app_mutex() -> None:
    """Announce that FrameMedic is running, for the installer/uninstaller. Held until the process exits."""
    global _mutex_handle
    if os.name != "nt" or _mutex_handle:
        return
    try:
        # Local\ for this session, Global\ so an installer in another session (e.g. a run while nobody is
        # logged in) sees it too
        _mutex_handle = [ctypes.windll.kernel32.CreateMutexW(None, False, APP_MUTEX),
                         ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\" + APP_MUTEX)]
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
    if not os.path.isabs(p):
        return ""                                # only a full path: a relative one depends on the current folder
    if os.path.isfile(p):
        return p if (os.name != "nt" or p.lower().endswith(".exe")) else ""   # a program, never a command script
    if os.path.isdir(p):
        for c in (os.path.join(p, _exe(name)), os.path.join(p, "bin", _exe(name))):
            if os.path.isfile(c):
                return c
    return ""


def _on_path(exe: str) -> str:
    """exe in a folder on PATH: only absolute folders, never the current one (Windows would otherwise look in
    the folder FrameMedic was started from first, and run whatever ffmpeg.exe is there)."""
    here = os.path.normcase(os.path.abspath(os.getcwd()))
    for d in (os.environ.get("PATH") or "").split(os.pathsep):
        d = d.strip().strip('"')
        if not d or not os.path.isabs(d) or os.path.normcase(os.path.abspath(d)) == here:
            continue
        c = os.path.join(d, exe)
        if os.path.isfile(c):
            return c
    return ""


def auto_find(name: str) -> str:
    exe = _exe(name)
    hit = _on_path(exe)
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
            expanded = os.path.expandvars(os.path.expanduser(configured.strip().strip('"')))
            problem = (f"{configured} isn't a full path; choose {_exe(n)} again" if not os.path.isabs(expanded)
                       else f"{configured} isn't a program: choose {_exe(n)} itself (a .cmd or .bat wrapper isn't "
                            "used)" if os.name == "nt" and os.path.isfile(expanded)
                       else f"{configured} doesn't contain {_exe(n)}")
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


def setup_running() -> bool:
    """Is FrameMedic's installer running (it holds this mutex while it works)?"""
    if os.name != "nt":
        return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenMutexW.restype = ctypes.c_void_p
    k32.OpenMutexW.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_wchar_p]
    for name in ("FrameMedicSetup", "Global\\FrameMedicSetup"):
        h = k32.OpenMutexW(0x00100000, False, name)      # SYNCHRONIZE
        if h:
            k32.CloseHandle(ctypes.c_void_p(h))
            return True
        if ctypes.get_last_error() == 5:                  # ERROR_ACCESS_DENIED: it exists, owned by another account
            return True
    return False

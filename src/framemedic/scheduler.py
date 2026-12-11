"""The nightly Windows scheduled task, which runs this same program headless ("run")."""
from __future__ import annotations

import os
import sys

from . import APP_ID
from .proc import run_tool, system_powershell

TASK_NAME = APP_ID


def launch_command() -> tuple[str, str, str]:
    """(executable, arguments, working dir) that start a headless run."""
    if getattr(sys, "frozen", False):
        return sys.executable, "run", os.path.dirname(sys.executable)
    # running from source: use pythonw (no console window)
    exe = sys.executable
    w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    src = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return (w if os.path.exists(w) else exe), "-m framemedic run", src


def _ps(script: str, timeout: float = 60) -> tuple[bool, str]:
    rc, out, err, _ = run_tool([system_powershell(), "-NoProfile", "-NonInteractive", "-Command", script], timeout,
                               low_priority=False, abortable=False)
    return rc == 0, (out + err).strip()


def _q(s: str) -> str:
    """A PowerShell single-quoted string. PowerShell also treats the curly quotes ‘ ’ ‚ ‛ as single quotes,
    so each of them is doubled too."""
    for ch in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
        s = s.replace(ch, ch * 2)
    return "'" + s + "'"


def time_limit_minutes(start_at: str, end_at: str | None, grace_minutes: float = 3) -> int:
    """Task Scheduler's hard stop: the active-hours window plus room for a graceful stop.
    0 = no limit (no end time: a run continues until it's finished)."""
    from .active_hours import window_minutes
    w = window_minutes(start_at, end_at)
    return 0 if w is None else int(w + grace_minutes + 30)


def install(start_at: str, end_at: str | None = None, when_logged_off: bool = False,
            grace_minutes: float = 3) -> tuple[bool, str]:
    """Daily trigger at the start of active hours, plus one at log-on so a run that was cut short by a
    restart picks up again (a run started outside active hours exits straight away)."""
    exe, args, wd = launch_command()
    logon = "S4U" if when_logged_off else "Interactive"
    limit = time_limit_minutes(start_at, end_at, grace_minutes)
    limit_ps = "([TimeSpan]::Zero)" if limit == 0 else f"(New-TimeSpan -Minutes {limit})"
    extra = "" if when_logged_off else "$t2 = New-ScheduledTaskTrigger -AtLogOn -User \"$env:USERDOMAIN\\$env:USERNAME\"\n"
    triggers = "@($t)" if when_logged_off else "@($t, $t2)"
    script = f"""
$ErrorActionPreference = 'Stop'
$a = New-ScheduledTaskAction -Execute {_q(exe)} -Argument {_q(args)} -WorkingDirectory {_q(wd)}
$t = New-ScheduledTaskTrigger -Daily -At {_q(start_at)}
{extra}$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit {limit_ps} -MultipleInstances IgnoreNew `
     -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 7
$p = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\\$env:USERNAME" -LogonType {logon} -RunLevel Limited
Register-ScheduledTask -TaskName {_q(TASK_NAME)} -Action $a -Trigger {triggers} -Settings $s -Principal $p `
     -Description 'Nightly media check' -Force | Out-Null
'ok'
"""
    ok, msg = _ps(script)
    if not ok and when_logged_off:
        msg += "\n(Running when logged off needs this app to be started as administrator once.)"
    return ok, msg


def install_from_settings(sch: dict) -> tuple[bool, str]:
    return install(sch["start_at"], sch.get("end_at"), sch.get("run_when_logged_off", False),
                   sch.get("grace_minutes", 3))


def runs_other_copy(st: dict) -> str | None:
    """The other program the task starts, if it isn't this copy of FrameMedic (None when it's this one)."""
    exe = (st.get("execute") or "").strip().strip('"')
    mine, _args, _wd = launch_command()
    if not exe or os.path.normcase(os.path.normpath(exe)) == os.path.normcase(os.path.normpath(mine)):
        return None
    return exe


def needs_repair(sch: dict, st: dict) -> bool:
    """Automatic runs are on but the task is missing or starts a different copy."""
    return bool(sch.get("enabled")) and (not st.get("installed") or runs_other_copy(st) is not None)


def auto_repair(sch: dict) -> str | None:
    """Repoint the task at this copy when the copy it starts no longer exists (FrameMedic was moved, or
    switched from the portable exe to the installed one). Only for the built app, never when running
    from source. Returns a message when it changed something."""
    if not getattr(sys, "frozen", False) or not sch.get("enabled"):
        return None
    st = status()
    other = runs_other_copy(st) if st.get("installed") else None
    if not other or os.path.exists(other):
        return None
    ok, msg = install_from_settings(sch)
    if not ok:
        return f"couldn't repoint the scheduled task from {other}: {msg}"
    return f"repointed the scheduled task from {other} (no longer there) to {launch_command()[0]}"


def remove() -> tuple[bool, str]:
    return _ps(f"Unregister-ScheduledTask -TaskName {_q(TASK_NAME)} -Confirm:$false; 'ok'")


def status() -> dict:
    ok, out = _ps(f"""
$t = Get-ScheduledTask -TaskName {_q(TASK_NAME)} -ErrorAction SilentlyContinue
if (-not $t) {{ 'none'; exit }}
$i = Get-ScheduledTaskInfo -TaskName {_q(TASK_NAME)}
"$($t.State)|$($i.LastRunTime)|$($i.LastTaskResult)|$($i.NextRunTime)|$($t.Actions[0].Execute)"
""")
    if not ok or out.strip() in ("", "none"):
        return {"installed": False}
    parts = out.strip().splitlines()[-1].split("|")
    return {"installed": True, "state": parts[0], "last_run": parts[1] if len(parts) > 1 else "",
            "last_result": parts[2] if len(parts) > 2 else "", "next_run": parts[3] if len(parts) > 3 else "",
            "execute": parts[4] if len(parts) > 4 else ""}


def run_now() -> tuple[bool, str]:
    return _ps(f"Start-ScheduledTask -TaskName {_q(TASK_NAME)}; 'ok'")

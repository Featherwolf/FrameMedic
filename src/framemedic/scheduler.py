"""The nightly Windows scheduled task, which runs this same program headless ("run")."""
from __future__ import annotations

import os
import sys

from . import APP_ID
from .proc import run_tool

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
    rc, out, err, _ = run_tool(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout,
                               low_priority=False)
    return rc == 0, (out + err).strip()


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def install(start_at: str, max_hours: float = 7, when_logged_off: bool = False) -> tuple[bool, str]:
    exe, args, wd = launch_command()
    logon = "S4U" if when_logged_off else "Interactive"
    script = f"""
$ErrorActionPreference = 'Stop'
$a = New-ScheduledTaskAction -Execute {_q(exe)} -Argument {_q(args)} -WorkingDirectory {_q(wd)}
$t = New-ScheduledTaskTrigger -Daily -At {_q(start_at)}
$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours {max_hours}) -MultipleInstances IgnoreNew `
     -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 7
$p = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\\$env:USERNAME" -LogonType {logon} -RunLevel Limited
Register-ScheduledTask -TaskName {_q(TASK_NAME)} -Action $a -Trigger $t -Settings $s -Principal $p `
     -Description 'Nightly media check' -Force | Out-Null
'ok'
"""
    ok, msg = _ps(script)
    if not ok and when_logged_off:
        msg += "\n(Running when logged off needs this app to be started as administrator once.)"
    return ok, msg


def remove() -> tuple[bool, str]:
    return _ps(f"Unregister-ScheduledTask -TaskName {_q(TASK_NAME)} -Confirm:$false; 'ok'")


def status() -> dict:
    ok, out = _ps(f"""
$t = Get-ScheduledTask -TaskName {_q(TASK_NAME)} -ErrorAction SilentlyContinue
if (-not $t) {{ 'none'; exit }}
$i = Get-ScheduledTaskInfo -TaskName {_q(TASK_NAME)}
"$($t.State)|$($i.LastRunTime)|$($i.LastTaskResult)|$($i.NextRunTime)"
""")
    if not ok or out.strip() in ("", "none"):
        return {"installed": False}
    parts = out.strip().splitlines()[-1].split("|")
    return {"installed": True, "state": parts[0], "last_run": parts[1] if len(parts) > 1 else "",
            "last_result": parts[2] if len(parts) > 2 else "", "next_run": parts[3] if len(parts) > 3 else ""}


def run_now() -> tuple[bool, str]:
    return _ps(f"Start-ScheduledTask -TaskName {_q(TASK_NAME)}; 'ok'")

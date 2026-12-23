"""Drive health: asking the drives, and keeping what they said.

Uses smartctl (smartmontools) when the user has it installed; it is never bundled. Reading SMART data with smartctl
needs administrator rights (NVMe drives usually answer without), so what Windows itself reports is read too. What the
answers mean, and what's kept from one check to the next, is in drives.py."""
from __future__ import annotations

import json
import logging
import re

from . import drives, proc
from .proc import run_tool, system_powershell
from .util import now

log = logging.getLogger("framemedic")

# Everything Windows says about the disks, in one answer. Numbers where Windows has them (its words are the same in
# every language, but two states at once come out in another shape). Counters are for administrators only.
_SCRIPT = """
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch {}
function Get-Raw($o, $n) { $p = $o.CimInstanceProperties[$n]; if ($p) { $p.Value } }
$letters = @{}
try {
  foreach ($p in Get-Partition) {
    if ([int]$p.DriveLetter) { $k = [string]$p.DiskNumber; $letters[$k] = [string]$letters[$k] + $p.DriveLetter }
  }
} catch {}
$disks = @(foreach ($d in Get-PhysicalDisk) {
  $c = $null
  if (ADMIN) { try { $c = $d | Get-StorageReliabilityCounter } catch {} }
  $id = [string]$d.DeviceId
  [pscustomobject]@{
    id = $id; model = [string]$d.FriendlyName; serial = [string]$d.SerialNumber; uid = [string]$d.UniqueId
    health = (Get-Raw $d 'HealthStatus'); ops = (@(Get-Raw $d 'OperationalStatus') -join ',')
    bus = (Get-Raw $d 'BusType'); media = (Get-Raw $d 'MediaType'); size = $d.Size; letters = [string]$letters[$id]
    temp = $c.Temperature; errors = $c.ReadErrorsUncorrected; wear = $c.Wear; hours = $c.PowerOnHours
  }
})
@{ ok = $true; disks = $disks } | ConvertTo-Json -Compress -Depth 3
"""


def _stopped() -> bool:
    return False


def _run(cmd: list[str], timeout: float, stop) -> tuple[int, str, str, bool]:
    return run_tool(cmd, timeout, low_priority=False, abortable=False, stop=stop)


def _json(out: str):
    try:
        return json.loads(out.lstrip("\ufeff"))
    except (ValueError, RecursionError):
        return None


def _windows_disks(admin: bool = False, stop=_stopped) -> list[dict] | None:
    """Windows' reading of each disk, or None when it couldn't be asked."""
    script = _SCRIPT.replace("ADMIN", "$true" if admin else "$false")
    rc, out, err, late = _run([system_powershell(), "-NoProfile", "-NonInteractive", "-Command", script], 60, stop)
    answer = None if late else _json(out)
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        return None
    found = answer.get("disks")
    # (a PC without a single disk is one that couldn't say)
    return [drives.judge_windows(d) for d in drives.dicts([found] if isinstance(found, dict) else found)] or None


_DENIED = re.compile(r"permission|access denied|administrator|Error=5\b", re.I)


def _smartctl_disks(smartctl: str, admin: bool = False, stop=_stopped) -> tuple[list[dict], bool]:
    """(smartctl's reading of each device, whether it could list them). Each is read on its own: one that's denied,
    doesn't answer or answers nonsense costs no other its reading. Stop ends it with what was read so far."""
    rc, out, err, late = _run([smartctl, "--scan-open", "-j"], 60, stop)
    found = None if late else _json(out)
    devices = found.get("devices") if isinstance(found, dict) else None
    if not isinstance(devices, list):
        return [], False
    got, stopped = [], False
    for dev in drives.dicts(devices):
        name = dev.get("name")
        if not isinstance(name, str) or not name:
            continue
        if stopped or stop():
            stopped = True
            got.append(drives.unread(name, "skipped"))
            continue
        if not admin and _DENIED.search(drives.words_of(dev.get("open_error"))):
            got.append(drives.unread(name, "denied"))
            continue
        kind = ["-d", dev["type"]] if isinstance(dev.get("type"), str) and dev["type"] else []
        try:
            rc, out, err, late = _run([smartctl, "-a", "--json=o"] + kind + [name], 90, stop)
        except proc.Aborted:
            stopped = True
            got.append(drives.unread(name, "skipped"))
            continue
        got.append(drives.unread(name, "timeout") if late else _one(name, _json(out)))
    return got, True


def _one(name: str, j) -> dict:
    if not isinstance(j, dict):
        return drives.unread(name, "failed")
    tool = drives.as_dict(j.get("smartctl"))
    said = " ".join(drives.words_of(m.get("string")) for m in drives.dicts(tool.get("messages")))
    code = drives.number(tool.get("exit_status"))
    if code is not None and int(code) & 2 and _DENIED.search(said):
        return drives.unread(name, "denied")
    return drives.judge_smart(name, j)


def read(smartctl: str = "", admin: bool = False, stop=_stopped) -> tuple[list[dict] | None, list[dict], bool]:
    """Ask Windows and smartctl about every disk: (Windows' readings or None, smartctl's, whether it could list any)."""
    win, smart, listed = None, [], False
    try:
        win = _windows_disks(admin, stop)
        if smartctl:
            smart, listed = _smartctl_disks(smartctl, admin, stop)
    except proc.Aborted:                         # (Stop: what was read so far counts)
        pass
    except OSError as e:                         # one of the programs couldn't be started
        log.warning("drive health: %s", e)
    return win, smart, listed


def check_and_record(con, smartctl: str = "", stop=_stopped) -> tuple[list[dict], bool]:
    """One drive check, the same way everywhere (each run and Check now). Returns (the drives as latest() lists them,
    whether they were saved): ones that couldn't be saved still count for the run that read them.

    The disks are read first. Then, in one transaction, what's saved is loaded, the readings are merged into it and
    the result is saved, so a check that ends later never undoes what another found meanwhile. A check that read only
    some of it (Stop, no answer) loses nothing: what it didn't read is carried on."""
    admin = proc.is_admin()
    win, smart, listed = read(smartctl, admin, stop)
    if win is None and not any(s["outcome"] == "read" for s in smart):
        return [], True                          # (nothing read: nothing to save)
    t = now()
    try:
        con.commit()
        con.execute("BEGIN IMMEDIATE")
        found = drives.merge(_load(con), win, smart, t, admin, listed)
        _save(con, found, t)
        con.commit()
        return _rows(found, t), True
    except Exception as e:                       # noqa: BLE001
        log.warning("the drive check couldn't be saved (%s); its readings are used for this run", e)
        try:
            con.rollback()
        except Exception:                        # noqa: BLE001
            pass
    try:
        saved = _load(con)
    except Exception:                            # noqa: BLE001 - (what it just read counts all the same)
        saved = []
    return _rows(drives.merge(saved, win, smart, t, admin, listed), t), False


def _rows(states: list[dict], at: float) -> list[dict]:
    t = now()
    return sorted((drives.row(s, at, t) for s in states if not s.get("forgotten")), key=drives.order)


def _save(con, states: list[dict], t: float) -> None:
    top = con.execute("SELECT COALESCE(MAX(rowid), 0) FROM drive_health").fetchone()[0]
    for s in states:
        r = drives.row(s, t, t)
        con.execute("INSERT INTO drive_health(at,disk,model,serial,status,detail,state) VALUES(?,?,?,?,?,?,?)",
                    (t, r["disk"], r["model"], r["serial"], r["status"], r["detail"], json.dumps(s)))
    # only the newest check's state is ever needed (whatever its clock said)
    con.execute("UPDATE drive_health SET state=NULL WHERE rowid <= ? AND state IS NOT NULL", (top,))
    con.execute("DELETE FROM drive_health WHERE rowid <= ? AND at < ?", (top, t - 400 * 86400,))


def _state(r: dict) -> dict:
    try:
        s = json.loads(r.get("state") or "")
        if drives.valid(s):
            return s
    except (TypeError, ValueError, KeyError, RecursionError):
        pass
    return drives.from_row(r)


def _saved(con) -> list[tuple[int | None, float, dict]]:
    """The drives as last saved: (row, when, state). The newest check is the one saved last, whatever its clock said.

    When an older copy of FrameMedic checked after this one (it can't save a state), this version's own check still
    holds; of the older one's rows only the failing ones count, so neither can clear what it can't judge."""
    mine, newer = [], []
    cur = con.execute("SELECT rowid AS row, * FROM drive_health ORDER BY rowid DESC")
    try:
        for r in map(dict, cur):                 # (from the newest back, only as far as needed)
            if r.get("state") is not None:       # (no such column until this version has opened the database)
                mine.append(r)
            elif mine:
                break
            elif not newer or r["at"] == newer[0]["at"]:
                newer.append(r)
    finally:
        cur.close()
    return [(r["row"], r["at"], _state(r)) for r in reversed(mine)] + [
        (None, r["at"], drives.from_row(r)) for r in reversed(newer) if not mine or r["status"] == "failing"]


def _load(con) -> list[dict]:
    return [s for _row, _at, s in _saved(con)]


def latest(con) -> list[dict]:
    """The drives as last checked, the worst first. status is one of the four words every version knows; kind says more
    (drives.LOOK has its words and colour)."""
    t = now()
    out = [{**drives.row(s, at, t), "id": row} for row, at, s in _saved(con) if not s.get("forgotten")]
    return sorted(out, key=drives.order)


def last_check(con) -> float | None:
    """When the drives were last checked."""
    r = con.execute("SELECT at FROM drive_health ORDER BY rowid DESC LIMIT 1").fetchone()
    return r[0] if r else None


def can_forget(r: dict) -> bool:
    return bool(r.get("id")) and drives.can_forget(r.get("state"))


def can_see(r: dict) -> bool:
    """Is there only a warning, to hide with "I've seen this"?"""
    return bool(r.get("id")) and r["kind"] == "warning"


def _change(con, r: dict, change) -> bool:
    """Change one drive in the newest check, in place (it isn't a new check). change(state) returns whether it did.
    False when it didn't, or when a newer check was saved since the list was read."""
    con.commit()
    con.execute("BEGIN IMMEDIATE")
    try:
        row = con.execute("SELECT rowid AS row, * FROM drive_health WHERE rowid=? AND state IS NOT NULL",
                          (r.get("id"),)).fetchone()
        s = _state(dict(row)) if row else None
        if s is None or not change(s):
            con.rollback()
            return False
        new = drives.row(s, row["at"], now())
        con.execute("UPDATE drive_health SET status=?, detail=?, state=? WHERE rowid=?",
                    (new["status"], new["detail"], json.dumps(s), row["row"]))
        con.commit()
        return True
    except BaseException:
        con.rollback()
        raise


def forget(con, r: dict) -> bool:
    """Stop counting a drive that's gone, or a failing finding nothing can read any more (see drives.can_forget)."""
    def change(s):
        if not drives.can_forget(s):
            return False
        drives.forget(s, now())
        return True
    return _change(con, r, change)


def seen(con, r: dict) -> bool:
    """"I've seen this": hide a drive's warnings until a number rises."""
    return _change(con, r, drives.mark_seen)

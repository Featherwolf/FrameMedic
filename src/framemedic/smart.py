"""Drive health.

Uses smartctl (smartmontools) when the user has it installed; it is never bundled. Reading SMART
data with smartctl needs administrator rights, so without them (or without smartctl) it falls back
to what Windows itself reports (Get-PhysicalDisk / Get-StorageReliabilityCounter).

Each disk ends up as: healthy | warning | failing | unknown, with a short human detail line."""
from __future__ import annotations

import json
import logging

from .proc import run_tool, system_powershell
from .util import human_size, now

log = logging.getLogger("framemedic")


def _ps_json(script: str, timeout: float = 60):
    rc, out, err, to = run_tool([system_powershell(), "-NoProfile", "-NonInteractive", "-Command", script],
                                timeout, low_priority=False, abortable=False)
    if rc != 0 or not out.strip():
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else [data]


def _windows_disks() -> list[dict]:
    disks = _ps_json("Get-PhysicalDisk | Select-Object DeviceId,FriendlyName,SerialNumber,HealthStatus,"
                     "OperationalStatus,Size,MediaType,BusType | ConvertTo-Json -Compress")
    try:                                         # extra counters: optional, never a reason to lose the health
        rel = {str(r.get("DeviceId")): r for r in _ps_json(
            "Get-PhysicalDisk | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue | "
            "Select-Object DeviceId,Temperature,ReadErrorsUncorrected,ReadErrorsTotal,Wear,PowerOnHours | "
            "ConvertTo-Json -Compress") if isinstance(r, dict)}
    except Exception:                            # noqa: BLE001
        rel = {}
    out = []
    for d in disks:
        did = str(d.get("DeviceId"))
        r = rel.get(did, {})
        health = str(d.get("HealthStatus") or "")
        status, notes = "healthy", []
        if health.lower() in ("unhealthy", "2"):
            status = "failing"
            notes.append("Windows reports the disk as unhealthy")
        elif health.lower() in ("warning", "1"):
            status = "warning"
            notes.append("Windows reports a warning")
        unc = r.get("ReadErrorsUncorrected")
        if unc:
            status = "warning" if status == "healthy" else status
            notes.append(f"{unc} uncorrected read errors")
        temp = r.get("Temperature")
        if temp and temp >= 55:
            status = "warning" if status == "healthy" else status
            notes.append(f"running hot ({temp} C)")
        if not r:
            notes.append("detailed counters need administrator rights")
        out.append({"disk": f"Disk {did}", "model": (d.get("FriendlyName") or "").strip(),
                    "serial": (d.get("SerialNumber") or "").strip(), "status": status,
                    "temperature": temp, "power_on_hours": r.get("PowerOnHours"),
                    "size": d.get("Size"), "source": "Windows",
                    "detail": "; ".join(notes) or "no problems reported"})
    return out


def _smartctl_disks(smartctl: str) -> list[dict] | None:
    rc, out, err, to = run_tool([smartctl, "--scan-open", "-j"], 60, low_priority=False, abortable=False)
    try:
        devs = json.loads(out).get("devices", [])
    except (json.JSONDecodeError, AttributeError):
        return None
    if not devs:
        return None
    results = []
    for dev in devs:
        name = dev.get("name")
        args = [smartctl, "-a", "-j"] + (["-d", dev["type"]] if dev.get("type") else []) + [name]
        try:
            rc, out, err, to = run_tool(args, 90, low_priority=False, abortable=False)
            j = json.loads(out)
        except Exception:                        # noqa: BLE001 - this disk only: the others keep their results
            continue
        try:
            msgs = " ".join(m.get("string", "") for m in j.get("smartctl", {}).get("messages", []))
            if "permission" in msgs.lower() or "access denied" in msgs.lower() or "administrator" in msgs.lower():
                continue      # not elevated for this disk: Windows' data covers it
            results.append(classify_smartctl(name, j))
        except Exception:                        # noqa: BLE001 - a malformed report: this disk only
            continue
    return results or None


def classify_smartctl(name: str, j: dict) -> dict:
    attrs = {a.get("id"): a for a in (j.get("ata_smart_attributes") or {}).get("table", [])}

    def raw(i):
        a = attrs.get(i)
        return (a.get("raw") or {}).get("value", 0) if a else 0

    realloc, pending, offline, crc = raw(5), raw(197), raw(198), raw(199)
    passed = (j.get("smart_status") or {}).get("passed")
    nv = j.get("nvme_smart_health_information_log") or {}
    temp = (j.get("temperature") or {}).get("current")
    status, notes = "healthy", []
    if passed is False:
        status = "failing"
        notes.append("SMART overall-health self-assessment FAILED")
    if nv.get("critical_warning"):
        status = "failing"
        notes.append(f"NVMe critical warning {nv['critical_warning']}")
    if realloc and realloc > 100:
        status = "failing" if status != "failing" else status
        notes.append(f"{realloc} reallocated sectors")
    elif realloc:
        status = "warning" if status == "healthy" else status
        notes.append(f"{realloc} reallocated sectors")
    for val, what in ((pending, "pending (unreadable) sectors"), (offline, "offline-uncorrectable sectors")):
        if val:
            status = "warning" if status == "healthy" else status
            notes.append(f"{val} {what}")
    if crc:
        status = "warning" if status == "healthy" else status
        notes.append(f"{crc} interface CRC errors (often a cable)")
    if nv.get("media_errors"):
        status = "warning" if status == "healthy" else status
        notes.append(f"{nv['media_errors']} NVMe media errors")
    if nv.get("percentage_used", 0) >= 90:
        status = "warning" if status == "healthy" else status
        notes.append(f"{nv['percentage_used']}% of rated endurance used")
    if temp and temp >= 55:
        status = "warning" if status == "healthy" else status
        notes.append(f"running hot ({temp} C)")
    if passed is None and not nv:
        status = "unknown"
        notes.append("SMART not available for this device")
    return {"disk": name, "model": j.get("model_name") or j.get("model_family") or "",
            "serial": j.get("serial_number") or "", "status": status, "temperature": temp,
            "power_on_hours": (j.get("power_on_time") or {}).get("hours"),
            "size": (j.get("user_capacity") or {}).get("bytes"), "source": "smartctl",
            "detail": "; ".join(notes) or "no problems reported"}


_SEVERITY = {"unknown": 0, "healthy": 1, "warning": 2, "failing": 3}


def scan(smartctl: str = "") -> list[dict]:
    """Best available data per disk: smartctl where it could read SMART, Windows' view otherwise.
    (Without administrator rights smartctl can often read NVMe drives but not SATA disks.)"""
    try:
        win = _windows_disks()
    except Exception:                    # noqa: BLE001 - one source failing never hides the other
        win = []
    try:
        sc = (_smartctl_disks(smartctl) if smartctl else None) or []
    except Exception:                    # noqa: BLE001
        sc = []
    from collections import Counter

    def serial(d):
        return str(d.get("serial") or "").strip().upper()
    readable = [d for d in sc if d.get("status") != "unknown"]
    sc_n = Counter(serial(d) for d in readable if serial(d))
    win_n = Counter(serial(w) for w in win if serial(w))
    # merged only where one disk on each side has that serial; anything else is kept as reported
    good = {serial(d): d for d in readable if serial(d) and sc_n[serial(d)] == 1}
    out, used = [], set()
    for w in win:
        hit = good.get(serial(w)) if serial(w) and win_n[serial(w)] == 1 else None
        if hit:
            merged = {**hit, "disk": w["disk"]}
            # the worse of the two reports counts: a failure either one sees is never hidden by the other
            if _SEVERITY.get(w.get("status"), 0) > _SEVERITY.get(hit.get("status"), 0):
                merged.update(status=w["status"], detail=f"Windows: {w.get('detail') or w['status']}; "
                                                         f"SMART: {hit.get('detail') or hit.get('status')}")
            out.append(merged)
            used.add(id(hit))
        else:
            out.append(w)
    # smartctl's own reports not merged above (not seen by Windows, no serial, or a serial seen twice): each kept,
    # so a failure it found always reaches the brake
    out += [d for d in readable if id(d) not in used]
    return out or sc


def record(con, disks: list[dict]) -> None:
    t = now()
    for d in disks:
        detail = d["detail"]
        extra = []
        if d.get("size"):
            extra.append(human_size(d["size"]))
        if d.get("temperature"):
            extra.append(f"{d['temperature']} C")
        if d.get("power_on_hours"):
            extra.append(f"{d['power_on_hours']:,} h on")
        con.execute("INSERT INTO drive_health(at,disk,model,serial,status,detail) VALUES(?,?,?,?,?,?)",
                    (t, d["disk"], d["model"], d["serial"], d["status"],
                     detail + (f" [{', '.join(extra)}; {d.get('source', '')}]" if extra else f" [{d.get('source', '')}]")))
    con.execute("DELETE FROM drive_health WHERE at < ?", (t - 400 * 86400,))
    con.commit()


def latest(con) -> list[dict]:
    row = con.execute("SELECT MAX(at) FROM drive_health").fetchone()
    if not row or not row[0]:
        return []
    return [dict(r) for r in con.execute("SELECT * FROM drive_health WHERE at=? ORDER BY disk", (row[0],))]

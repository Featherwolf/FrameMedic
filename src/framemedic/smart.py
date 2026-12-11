"""Drive health.

Uses smartctl (smartmontools) when the user has it installed; it is never bundled. Reading SMART
data with smartctl needs administrator rights, so without them (or without smartctl) it falls back
to what Windows itself reports (Get-PhysicalDisk / Get-StorageReliabilityCounter).

Each disk ends up as: healthy | warning | failing | unknown, with a short human detail line.

This is 0.3.0-beta.14's drive check, with only these additions (each can only add a failure, never clear one):
PowerShell is Windows' own (from the system folder), Windows reporting a hardware error counts as failing,
when Windows and smartctl both read a disk, Windows reporting it failing is kept, and a failure SMART found
at its last check is kept until SMART reads that disk again (smartctl not found, a .cmd/.bat that's no longer
accepted, or one that can't read the disk this time)."""
from __future__ import annotations

import json
import logging
import re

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
    rel = {str(r.get("DeviceId")): r for r in _ps_json(
        "Get-PhysicalDisk | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue | "
        "Select-Object DeviceId,Temperature,ReadErrorsUncorrected,ReadErrorsTotal,Wear,PowerOnHours | "
        "ConvertTo-Json -Compress")}
    out = []
    for d in disks:
        did = str(d.get("DeviceId"))
        r = rel.get(did, {})
        health = str(d.get("HealthStatus") or "")
        status, notes = "healthy", []
        try:                                     # a hardware error Windows reports (never a reason to stop)
            op = d.get("OperationalStatus")
            ops = " ".join(str(x) for x in op) if isinstance(op, list) else str(op or "")
        except Exception:                        # noqa: BLE001
            ops = ""
        hw = re.search(r"(?i)predictive failure|\bfailed\b|hardware error|non-recoverable error", ops)
        if health.lower() in ("unhealthy", "2"):
            status = "failing"
            notes.append("Windows reports the disk as unhealthy")
        elif hw:
            status = "failing"
            notes.append(f"Windows reports '{hw.group(0)}'")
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
        rc, out, err, to = run_tool(args, 90, low_priority=False, abortable=False)
        try:
            j = json.loads(out)
        except json.JSONDecodeError:
            continue
        msgs = " ".join(m.get("string", "") for m in j.get("smartctl", {}).get("messages", []))
        if "permission" in msgs.lower() or "access denied" in msgs.lower() or "administrator" in msgs.lower():
            return None   # not elevated: fall back to Windows data
        results.append(classify_smartctl(name, j))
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


def scan(smartctl: str = "") -> list[dict]:
    """Best available data per disk: smartctl where it could read SMART, Windows' view otherwise.
    (Without administrator rights smartctl can often read NVMe drives but not SATA disks.)"""
    win = _windows_disks()
    sc = (_smartctl_disks(smartctl) if smartctl else None) or []
    good = {d["serial"].strip().upper(): d for d in sc if d["status"] != "unknown" and d.get("serial")}
    out, used = [], set()
    for w in win:
        hit = good.get((w.get("serial") or "").strip().upper())
        if hit:
            merged = {**hit, "disk": w["disk"]}
            if w.get("status") == "failing" and hit.get("status") != "failing":
                merged.update(status="failing",       # fixed text: saves wherever beta.14's reading saved
                              detail=f"Windows reports this disk failing; SMART: {hit.get('detail')}")
            out.append(merged)                   # a failure Windows reports is never hidden by smartctl
            used.add(id(hit))
        else:
            out.append(w)
    # smartctl-only devices (not seen by Windows' storage API) that it could read
    out += [d for d in good.values() if id(d) not in used]
    return out or sc


def check_and_record(con, smartctl: str = "") -> tuple[list[dict], bool]:
    """One drive check, the same way everywhere (each run and Check now): scan and save, as beta.14 did (a scan
    that fails saves nothing, so the last saved readings stay). Returns (the readings, whether they were saved);
    readings that couldn't be saved are still returned, so this run's pause for failing drives sees them."""
    disks = scan(smartctl)
    if disks:                                    # (nothing read: nothing is saved, as in beta.14)
        disks = _keep_smart_failures(con, disks)
    try:
        record(con, disks)
    except Exception as e:                       # noqa: BLE001
        log.warning("the drive check couldn't be saved (%s); its readings are used for this run", e)
        return disks, False
    return disks, True


_ALSO = "Windows also reports this disk failing; "
_KEPT_START = "SMART reported this disk failing at its last check"
_KEPT = _KEPT_START + " and hasn't read it since (check that smartctl.exe is chosen in Settings > App > " \
                      "Tools and can read this disk, for example run with administrator rights): "
_UNSEEN = "This disk wasn't found in this check. "


def _keep_smart_failures(con, disks: list[dict]) -> list[dict]:
    """Windows' view can't reassess what SMART found (Windows often still says healthy), so a failure the last
    saved check got from SMART stays failing until SMART reads that disk again (a reading from smartctl)."""
    try:
        saved = [d for d in latest(con) if d.get("status") == "failing"
                 and re.search(r"smartctl\]\s*$", d.get("detail") or "")]
    except Exception:                            # noqa: BLE001 - nothing saved to keep
        return disks
    out = list(disks)
    for d in saved:
        serial = (d.get("serial") or "").strip().upper()
        detail = re.sub(r"\s*\[[^\[\]]*\]\s*$", "", d.get("detail") or "")
        for p in (_UNSEEN, _ALSO):
            if detail.startswith(p):
                detail = detail[len(p):]
        if detail.startswith(_KEPT_START) and "): " in detail:
            detail = detail.split("): ", 1)[1]   # (worded once)
        detail = _KEPT + detail
        same = [i for i, n in enumerate(out) if (serial and (n.get("serial") or "").strip().upper() == serial)
                or (not serial and n.get("disk") == d.get("disk"))]
        if any(out[i].get("source") == "smartctl" for i in same):
            continue                             # SMART read this disk again: its reading counts, as in beta.14
        # what was saved, never this check's Windows details (a garbled counter there can't stop the save, as
        # SMART's reading would have replaced them in beta.14), and still marked as SMART's finding
        kept = {"disk": d.get("disk"), "model": d.get("model") or "", "serial": d.get("serial") or "",
                "status": "failing", "temperature": None, "power_on_hours": None, "size": None,
                "source": "smartctl", "detail": detail}
        if same:
            also = _ALSO if out[same[0]].get("status") == "failing" else ""
            out[same[0]] = {**kept, "detail": also + detail}
        else:
            out.append({**kept, "detail": _UNSEEN + detail})
    return out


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

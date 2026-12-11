"""Drive health.

Uses smartctl (smartmontools) when the user has it installed; it is never bundled. Reading SMART
data with smartctl needs administrator rights, so without them (or without smartctl) it falls back
to what Windows itself reports (Get-PhysicalDisk / Get-StorageReliabilityCounter).

Each disk ends up as: healthy | warning | failing | unknown, with a short human detail line."""
from __future__ import annotations

import json
import re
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


def _windows_disks(report: dict | None = None) -> list[dict]:
    disks = _ps_json("Get-PhysicalDisk | Select-Object DeviceId,FriendlyName,SerialNumber,HealthStatus,"
                     "OperationalStatus,Size,MediaType,BusType | ConvertTo-Json -Compress")
    try:                                         # extra counters: optional, never a reason to lose the health
        rel_rows = _ps_json(
            "Get-PhysicalDisk | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue | "
            "Select-Object DeviceId,Temperature,ReadErrorsUncorrected,ReadErrorsTotal,Wear,PowerOnHours | "
            "ConvertTo-Json -Compress")
    except Exception:                            # noqa: BLE001 - couldn't be read: the check didn't finish
        rel_rows = []
        if report is not None:
            report["complete"] = False
    rel = {str(r.get("DeviceId")): r for r in rel_rows if isinstance(r, dict)}
    try:
        strict_rel = {str(r.get("DeviceId")): r for r in rel_rows}       # as beta.14 read them
    except Exception:                            # noqa: BLE001
        strict_rel = None
        if report is not None:
            report["complete"] = False           # beta.14 stopped here: nothing earlier was cleared
    out = []
    if not isinstance(disks, (list, dict)) and report is not None:
        report["complete"] = False               # Windows' disk list couldn't be read
    for d in disks if isinstance(disks, list) else [disks] if isinstance(disks, dict) else []:
        if not isinstance(d, dict):
            if report is not None:
                report["complete"] = False       # an entry that couldn't be read: that disk wasn't checked
            continue
        did = _text(d.get("DeviceId"))
        # what decides the status first: a failure Windows reports is kept whatever else here is malformed
        health = _text(d.get("HealthStatus")).lower()
        op = d.get("OperationalStatus")
        ops = " ".join(_text(x) for x in op) if isinstance(op, list) else _text(op)
        status, notes = "healthy", []
        if health in ("unhealthy", "2") or re.search(r"(?i)predictive failure|\bfailed\b|hardware error|non-recoverable error", ops):
            status = "failing"
            notes.append("Windows reports the disk as " + ("unhealthy" if health in ("unhealthy", "2")
                                                            else f"'{ops.strip()[:40]}'"))
        elif health in ("warning", "1"):
            status = "warning"
            notes.append("Windows reports a warning")
        elif health not in ("healthy", "0"):
            status = "unknown"                   # Windows doesn't know: never counted as healthy
            notes.append("Windows doesn't know this disk's health")
        temp = hours = None
        try:                                     # optional details
            r = rel.get(did, {})
            unc = _num(r.get("ReadErrorsUncorrected"))
            if unc:
                status = "warning" if status == "healthy" else status
                notes.append(f"{unc:g} uncorrected read errors")
            temp = _num(r.get("Temperature"))
            if temp and temp >= 55:
                status = "warning" if status == "healthy" else status
                notes.append(f"running hot ({temp:g} C)")
            hours = _num(r.get("PowerOnHours"))
            if not r:
                notes.append("detailed counters need administrator rights")
        except Exception:                        # noqa: BLE001
            pass
        out.append(_as_strict_as_beta14({"disk": f"Disk {did}", "model": _text(d.get("FriendlyName")).strip(),
                                         "serial": _text(d.get("SerialNumber")).strip(), "status": status,
                                         "temperature": temp, "power_on_hours": hours,
                                         "size": _num(d.get("Size")), "source": "Windows",
                                         "detail": "; ".join(notes) or "no problems reported"},
                                        lambda d=d: _beta14_windows_row(d, strict_rel), report))
    return out


def _as_strict_as_beta14(reading: dict, beta14, report: dict | None) -> dict:
    """Never weaker than 0.3.0-beta.14: that version's reading of the same data is worked out too. A failure
    either one finds counts; anything beta.14 couldn't read (it stopped the whole check, so no earlier failure
    was cleared) or this version found malformed makes this disk "unknown" (unless it's failing) and marks the
    check as not finished, so every earlier failure is kept."""
    try:
        old = beta14()
    except Exception:                            # noqa: BLE001
        old = None
    if old is None or reading.get("unreadable"):
        if report is not None:
            report["complete"] = False
    if old is None:
        failing = reading.get("status") == "failing"
        return {**reading, "status": "failing" if failing else "unknown", "unreadable": True,
                "detail": reading.get("detail") if failing else
                f"{reading.get('detail') or ''}; part of this disk's report couldn't be read".lstrip("; ")}
    both = (old.get("status"), reading.get("status"))
    status = ("failing" if "failing" in both else "unknown" if "unknown" in both else
              "warning" if "warning" in both else "healthy")
    out = {**reading, "status": status}
    if status == "failing" and reading.get("status") != "failing":
        out["detail"] = old.get("detail") or "failing"
    return out


def _beta14_windows_row(d: dict, rel: dict | None) -> dict:
    """0.3.0-beta.14's reading of one Windows disk, unchanged (raises where it raised)."""
    if rel is None:
        raise ValueError("reliability counters unreadable")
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
    (d.get("FriendlyName") or "").strip()
    serial = (d.get("SerialNumber") or "").strip()
    serial.strip().upper()
    _beta14_record_fields(d.get("Size"), temp, r.get("PowerOnHours"), (d.get("FriendlyName") or "").strip(),
                          serial, f"Disk {did}")
    return {"status": status, "serial": serial, "detail": "; ".join(notes) or "no problems reported"}


def _beta14_record_fields(size, temp, hours, *texts) -> None:
    """What 0.3.0-beta.14 did with a reading's details when saving it (raises where saving it failed, which
    kept the earlier saved readings)."""
    if size:
        human_size(size)
    if temp:
        f"{temp} C"
    if hours:
        f"{hours:,} h on"
    import sqlite3
    probe = sqlite3.connect(":memory:")
    try:
        for t in texts:                          # SQLite's own binding rules (range, text encoding)
            probe.execute("SELECT ?", (t,))
    finally:
        probe.close()


def _beta14_smartctl(name: str, j: dict) -> dict:
    """0.3.0-beta.14's reading of one smartctl report, unchanged (raises where it raised)."""
    " ".join(m.get("string", "") for m in j.get("smartctl", {}).get("messages", []))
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
        status = "failing"
        notes.append(f"{realloc} reallocated sectors")
    elif realloc:
        status = "warning" if status == "healthy" else status
    for val in (pending, offline, crc):
        if val:
            status = "warning" if status == "healthy" else status
    if nv.get("media_errors"):
        status = "warning" if status == "healthy" else status
    if nv.get("percentage_used", 0) >= 90:
        status = "warning" if status == "healthy" else status
    if temp and temp >= 55:
        status = "warning" if status == "healthy" else status
    if passed is None and not nv:
        status = "unknown"
    serial = j.get("serial_number") or ""
    if serial:
        serial.strip().upper()
    _beta14_record_fields((j.get("user_capacity") or {}).get("bytes"), temp, (j.get("power_on_time") or {}).get("hours"),
                          j.get("model_name") or j.get("model_family") or "", serial, name)
    return {"status": status, "serial": serial, "detail": "; ".join(notes) or "no problems reported"}


def _text(v) -> str:
    return v if isinstance(v, str) else ("" if v is None else str(v))


def _num(v):
    """A number from a report, or None (never an exception)."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _smartctl_disks(smartctl: str, report: dict | None = None) -> list[dict] | None:
    rc, out, err, to = run_tool([smartctl, "--scan-open", "-j"], 60, low_priority=False, abortable=False)
    try:
        devs = json.loads(out).get("devices", [])
    except (json.JSONDecodeError, AttributeError):
        if report is not None:
            report["complete"] = False           # smartctl's device list couldn't be read
        return None
    if not isinstance(devs, list):
        if report is not None:
            report["complete"] = False
        return None
    if not devs:
        return None
    results = []
    for dev in devs:
        try:                                     # each listed device on its own
            name = dev.get("name")
            if not isinstance(name, str) or not name:
                raise ValueError("a device entry without a name")
            if dev.get("type") and not isinstance(dev.get("type"), str):
                raise ValueError("a device entry with a type that isn't text")
            args = [smartctl, "-a", "-j"] + (["-d", dev["type"]] if isinstance(dev.get("type"), str) else []) + [name]
            rc, out, err, to = run_tool(args, 90, low_priority=False, abortable=False)
            j = json.loads(out)
        except Exception:                        # noqa: BLE001 - this disk only: the others keep their results
            if report is not None:
                report["complete"] = False
            continue
        if not isinstance(j, dict):              # no report for this disk: it wasn't checked
            if report is not None:
                report["complete"] = False
            continue
        try:
            d = classify_smartctl(name, j)       # its own verdict first
        except Exception:                        # noqa: BLE001 - a malformed report: this disk only
            if report is not None:
                report["complete"] = False
            continue
        d = _as_strict_as_beta14(d, lambda name=name, j=j: _beta14_smartctl(name, j), report)
        try:
            raw = ((j.get("smartctl") or {}).get("messages") or []) if isinstance(j, dict) else []
            msgs = " ".join(str(m.get("string", "")) for m in raw if isinstance(m, dict)) if isinstance(raw, list) else ""
        except Exception:                        # noqa: BLE001
            msgs = ""
        denied = any(w in msgs.lower() for w in ("permission", "access denied", "administrator"))
        if denied and d["status"] != "failing":
            if report is not None:
                report["complete"] = False       # SMART couldn't be read for this disk this time
            continue      # nothing failing in what it could read: Windows' view is shown for it
        if d.get("unreadable") and report is not None:
            report["complete"] = False
        results.append(d)
    return results or None


def _report_malformed(j: dict) -> bool:
    """True if a section of a smartctl report that FrameMedic reads isn't the shape it should be (then the
    reading can't reassess the disk)."""
    def num_or_absent(d, k):
        v = d.get(k)
        return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))
    ss = j.get("smart_status")
    if "smart_status" in j and (not isinstance(ss, dict) or ("passed" in ss and not isinstance(ss["passed"], bool))):
        return True
    nv = j.get("nvme_smart_health_information_log")
    if "nvme_smart_health_information_log" in j and (not isinstance(nv, dict) or
                           not all(num_or_absent(nv, k) for k in ("critical_warning", "media_errors", "percentage_used"))):
        return True
    at = j.get("ata_smart_attributes")
    if "ata_smart_attributes" in j:              # present but null, or not the right shape: not readable
        if not isinstance(at, dict) or ("table" in at and not isinstance(at["table"], list)):
            return True
        for a in at.get("table") or []:
            if not isinstance(a, dict) or not isinstance(a.get("id"), int) or isinstance(a.get("id"), bool):
                return True
            if a["id"] in (5, 197, 198, 199) and (not isinstance(a.get("raw"), dict) or not num_or_absent(a["raw"], "value")):
                return True
    for sec in ("temperature", "power_on_time", "user_capacity"):
        if sec in j and not isinstance(j.get(sec), dict):
            return True
    return isinstance(j.get("temperature"), dict) and not num_or_absent(j["temperature"], "current")


def classify_smartctl(name: str, j: dict) -> dict:
    def section(k):
        v = j.get(k)
        return v if isinstance(v, dict) else {}
    # what decides the status first: a failure the drive reports is kept whatever else here is malformed
    passed = section("smart_status").get("passed")
    nv = section("nvme_smart_health_information_log")
    status, notes = "healthy", []
    if passed is False:
        status = "failing"
        notes.append("SMART overall-health self-assessment FAILED")
    cw = nv.get("critical_warning")
    if cw not in (None, 0, False, "") and not (isinstance(cw, float) and cw == 0):
        status = "failing"                       # any critical warning, even one that can't be read as a number
        notes.append(f"NVMe critical warning {_text(cw)[:20]}")
    temp = None
    unreadable = _report_malformed(j)            # anything malformed: this reading can't say the disk is fine
    try:                                         # optional details
        status, temp = _smartctl_details(j, nv, status, notes)
    except Exception:                            # noqa: BLE001
        unreadable = True
    if passed is None and not nv and status != "failing":
        status = "unknown"
        notes.append("SMART not available for this device")
    if unreadable and status != "failing":
        status = "unknown"                       # not a reading that can say the disk is fine
        notes.append("part of the SMART report couldn't be read")
    return {"disk": name, "model": _text(j.get("model_name") or j.get("model_family")),
            "serial": _text(j.get("serial_number")), "status": status, "temperature": temp, "unreadable": unreadable,
            "power_on_hours": _num(section("power_on_time").get("hours")),
            "size": _num(section("user_capacity").get("bytes")), "source": "smartctl",
            "detail": "; ".join(notes) or "no problems reported"}


def _smartctl_details(j: dict, nv: dict, status: str, notes: list) -> tuple[str, object]:
    def sec(d, k):
        v = d.get(k) if isinstance(d, dict) else None
        return v if isinstance(v, dict) else {}
    table = sec(j, "ata_smart_attributes").get("table")
    table = [a for a in (table if isinstance(table, list) else []) if isinstance(a, dict)]

    def raw(i):
        # every entry for that counter, each read on its own: a malformed entry never hides a valid one
        vals = [_num(sec(a, "raw").get("value")) for a in table
                if isinstance(a.get("id"), int) and not isinstance(a.get("id"), bool) and a.get("id") == i]
        vals = [v for v in vals if v is not None]
        return max(vals) if vals else 0

    # the counters that decide failing come first; a malformed optional field (such as the temperature)
    # never changes them
    realloc, pending, offline, crc = raw(5), raw(197), raw(198), raw(199)
    temp = _num(sec(j, "temperature").get("current"))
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
    if _num(nv.get("media_errors")):
        status = "warning" if status == "healthy" else status
        notes.append(f"{nv['media_errors']} NVMe media errors")
    if (_num(nv.get("percentage_used")) or 0) >= 90:
        status = "warning" if status == "healthy" else status
        notes.append(f"{nv['percentage_used']}% of rated endurance used")
    if temp and temp >= 55:
        status = "warning" if status == "healthy" else status
        notes.append(f"running hot ({temp} C)")
    return status, temp


_SEVERITY = {"unknown": 0, "healthy": 1, "warning": 2, "failing": 3}


def scan(smartctl: str = "", report: dict | None = None) -> list[dict]:
    """Best available data per disk: smartctl where it could read SMART, Windows' view otherwise.
    (Without administrator rights smartctl can often read NVMe drives but not SATA disks.) report["complete"]
    is set False when a source couldn't be read (then earlier failures are kept: see keep_failures)."""
    report = report if report is not None else {}
    report["complete"] = True
    try:
        win = _windows_disks(report)
    except Exception:                    # noqa: BLE001 - one source failing never hides the other
        win = []
        report["complete"] = False
    report["ran"] = {"Windows"} if report.get("complete") else set()
    try:
        got = _smartctl_disks(smartctl, report) if smartctl else None
        if got is not None:
            report["ran"].add("smartctl")
        sc = got or []
    except Exception:                    # noqa: BLE001
        sc = []
        report["complete"] = False
    from collections import Counter

    def serial(d):
        return str(d.get("serial") or "").strip().upper()
    sc = [dict(d, checks={"smartctl": d.get("status")}) for d in sc if isinstance(d, dict)]
    win = [dict(w, checks={"Windows": w.get("status")}) for w in win if isinstance(w, dict)]
    sc_n = Counter(serial(d) for d in sc if serial(d))          # every reading counts, unknown ones too
    win_n = Counter(serial(w) for w in win if serial(w))
    # merged only where exactly one disk on each side has that serial and SMART could read it
    good = {serial(d): d for d in sc if serial(d) and sc_n[serial(d)] == 1 and d.get("status") != "unknown"}
    out, used = [], set()
    for w in win:
        hit = good.get(serial(w)) if serial(w) and win_n[serial(w)] == 1 else None
        if hit:
            ws, hs = w.get("status"), hit.get("status")
            finders = [k for k, v in (("Windows", ws), ("smartctl", hs)) if v == "failing"]
            merged = {**hit, "disk": w["disk"], "checks": {"Windows": ws, "smartctl": hs},
                      "source": "+".join(finders) if finders else "Windows+smartctl"}
            # the worse of the two reports counts: a failure either one sees is never hidden by the other
            if _SEVERITY.get(ws, 0) > _SEVERITY.get(hs, 0):
                merged.update(status=ws, detail=f"Windows: {w.get('detail') or ws}; "
                                                f"SMART: {hit.get('detail') or hs}")
            out.append(merged)
            used.add(id(hit))
        else:
            out.append(w)
    # smartctl's own readings not merged above (not seen by Windows, no serial, a serial seen twice, or one it
    # couldn't read): each kept, so a failure it found always reaches the brake and a duplicate is always seen
    out += [d for d in sc if id(d) not in used]
    return out


def source_of(d: dict) -> str:
    """Which checks a reading came from ("smartctl", "Windows" or "Windows+smartctl"), new or saved."""
    src = _text(d.get("source"))
    if src:
        return src
    m = re.search(r"\[([^\[\]]*)\]\s*$", _text(d.get("detail")))     # the last [...] that record() added
    last = m.group(1).split(";")[-1].strip() if m else ""
    return last if last in ("smartctl", "Windows", "Windows+smartctl") else ""


def keep_failures(prev: list[dict], new: list[dict], complete: bool, ran: set | None = None) -> list[dict]:
    """A failure is never cleared by a check that couldn't finish: if anything couldn't be read, every disk last
    reported failing stays failing. After a complete check, a failure clears only when exactly one reading of
    that disk (by serial, or by name when it has none) came back, with a known result, from each kind of check
    that found the failure (SMART for what SMART found, Windows for what Windows found); a disk the complete
    check doesn't see at all is gone."""
    out = list(new)
    for d in prev or []:
        if not isinstance(d, dict) or d.get("status") != "failing":
            continue
        ser = _text(d.get("serial")).strip().upper()
        src = source_of(d)

        def same(n):
            return isinstance(n, dict) and ((ser and _text(n.get("serial")).strip().upper() == ser) or
                                            (not ser and _text(n.get("disk")) == _text(d.get("disk"))))
        readings = [n for n in new if same(n)]
        if complete:
            if not readings:
                found_by = [k for k in ("smartctl", "Windows") if k in src] or ["Windows", "smartctl"]
                if ran is None or all(k in ran for k in found_by):
                    continue                     # every check that found it ran, and none sees this disk now
            one = readings[0] if len(readings) == 1 else None
            checks = (one.get("checks") or {k: one.get("status") for k in (source_of(one) or "reading").split("+") if k}) \
                if one is not None else {}
            kinds = [k for k in ("smartctl", "Windows") if k in src] or list(checks)
            if one is not None and one.get("status") not in ("unknown", "failing") and kinds and \
                    all(checks.get(k) not in (None, "unknown", "failing") for k in kinds):
                continue                         # re-checked, unambiguously, by each check that found it
        if any(n.get("status") == "failing" for n in readings):
            continue                             # still failing: this scan's own reading says so
        out.append({**{k: d.get(k) for k in ("disk", "model", "serial")}, "status": "failing", "source": src,
                    "detail": "not checked again by the check that found it; last reported failing"})
    return out


def check_and_record(con, smartctl: str = "") -> tuple[list[dict], bool]:
    """One drive check, the same way everywhere (each run and Check now): scan, keep failures the scan couldn't
    reassess, save. Returns (the readings, whether every drive could be read)."""
    rep: dict = {}
    found = scan(smartctl, rep)
    disks = keep_failures(latest(con), found, bool(rep.get("complete")), rep.get("ran", set()))
    try:
        record(con, disks)
    except Exception as e:                       # noqa: BLE001 - not saved: the readings still reach the brake
        log.warning("the drive check couldn't be saved (%s); its readings are used for this run", e)
        return disks, False
    return disks, bool(rep.get("complete"))


def record(con, disks: list[dict]) -> None:
    """Save one scan, whole or not at all (a half-saved scan could hide a failing disk from the brake)."""
    con.execute("SAVEPOINT drive_scan")
    try:
        _record_rows(con, disks)
    except BaseException:
        con.execute("ROLLBACK TO drive_scan")
        con.execute("RELEASE drive_scan")
        raise
    con.execute("RELEASE drive_scan")
    con.commit()


def _record_rows(con, disks: list[dict]) -> None:
    t = now()
    for d in disks:
        if not isinstance(d, dict):
            continue
        detail = _text(d.get("detail"))
        extra = []
        try:                                     # optional details: never a reason to lose the status
            if _num(d.get("size")):
                extra.append(human_size(d["size"]))
            if _num(d.get("temperature")):
                extra.append(f"{d['temperature']:g} C")
            if _num(d.get("power_on_hours")):
                extra.append(f"{d['power_on_hours']:,.0f} h on")
        except Exception:                        # noqa: BLE001
            extra = []
        status = d.get("status") if d.get("status") in _SEVERITY else "unknown"
        src = _storable(_text(d.get("source")))
        detail = _storable(detail)
        con.execute("INSERT INTO drive_health(at,disk,model,serial,status,detail) VALUES(?,?,?,?,?,?)",
                    (t, _storable(_text(d.get("disk"))), _storable(_text(d.get("model"))),
                     _storable(_text(d.get("serial"))), status,
                     detail + (f" [{', '.join(extra)}; {src}]" if extra and src else f" [{', '.join(extra)}]" if extra
                               else f" [{src}]" if src else "")))
    con.execute("DELETE FROM drive_health WHERE at < ?", (t - 400 * 86400,))


def _storable(t: str) -> str:
    """Text the database can always store (a character that can't be written as UTF-8 becomes a ?)."""
    return t.encode("utf-8", "replace").decode("utf-8")


def latest(con) -> list[dict]:
    row = con.execute("SELECT MAX(at) FROM drive_health").fetchone()
    if not row or not row[0]:
        return []
    return [dict(r) for r in con.execute("SELECT * FROM drive_health WHERE at=? ORDER BY disk", (row[0],))]

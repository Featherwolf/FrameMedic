"""What drives report, judged, and what's remembered about each drive from one check to the next.

Nothing here reads a disk or the database (smart.py does both), so every rule can be tried on its own.

A finding is one thing one source said about one drive ("500 reallocated sectors", from SMART). It goes away only when
the same source really reads that value again from the same drive. A check that couldn't (no administrator rights, no
answer in time, a damaged or made-up answer, the drive unplugged) carries it on as it was.

A failing finding pauses automatic replacements and deletions; a warning is shown; a note is only in the drive's
details."""
from __future__ import annotations

import copy
import re
from types import SimpleNamespace

from .util import fmt_ts

FAILING, WARNING, NOTE = "failing", "warning", "note"
RANK = {NOTE: 0, WARNING: 1, FAILING: 2}
DAY = 86400.0
VERSION = 1                 # of a saved state: one with another number is read like a row without any
FRESH = 30 * DAY            # how long a SMART reading is worth an "OK"
USB = 7
VIRTUAL_BUS = {14, 15, 16}  # virtual, file-backed virtual, Storage Spaces
VIRTUAL_MODEL = re.compile(r"covecube|virtual disk|storage space", re.I)


# ---------------------------------------------------------------------------- reading odd answers safely

def number(x):
    """x as a count, or None when it isn't one (a missing or odd value is never taken for 0)."""
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x < 1e30 else None


def _moment(x) -> bool:
    """Is x a time, or none? (One after 2100 is damage, and Windows can't even write it out.)"""
    return x is None or number(x) is not None and x < 4_102_444_800


def as_dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def dicts(x) -> list[dict]:
    return [e for e in x if isinstance(e, dict)] if isinstance(x, list) else []


def words_of(x) -> str:
    """x as text that can be saved (half a character can't be), or ""."""
    return x.encode("utf-8", "replace").decode("utf-8").strip() if isinstance(x, str) else ""


_NO_ID = {"5000000000000000", "5000000000000001", "0123456789ABCDEF", "123456789ABCDEF", "0123456789", "1234567890",
          "123456789", "12345678", "NONE", "NULL", "UNKNOWN", "NA", "DEFAULTSTRING", "TOBEFILLEDBYOEM"}


def norm(x) -> str:
    """A serial or id to compare by; "" for none, and for one that enclosures and cheap drives make up."""
    s = re.sub(r"[^0-9A-Z]", "", x.upper()) if isinstance(x, str) else ""
    return "" if len(set(s)) < 2 or s in _NO_ID else s


def device_number(name) -> int | None:
    """Windows' disk number in smartctl's name for it: /dev/sda is disk 0, /dev/sdaa 26, /dev/pd5 5."""
    m = re.fullmatch(r"/dev/(?:sd([a-z]{1,2})|pd(\d{1,3}))", name) if isinstance(name, str) else None
    if not m:
        return None
    if m.group(2):
        return int(m.group(2))
    n = 0
    for c in m.group(1):
        n = n * 26 + ord(c) - 96
    return n - 1


# ---------------------------------------------------------------------------- judging one answer

def _reading(source: str, **kw) -> dict:
    """findings: {code: finding}. checked: the codes whose value was really read, so a finding that's gone is gone.
    began: when the disk was asked."""
    r = {"source": source, "outcome": "read", "name": "", "number": None, "ids": {}, "model": "", "serial": "",
         "size": None, "ssd": None, "findings": {}, "checked": set(), "temp": None, "hours": None, "used": None,
         "answered": False, "full": False, "began": None, **kw}
    r["name"] = words_of(r["name"])
    return r


def _judge(r: dict, rules, *facts) -> dict:
    """Each rule on its own: one that meets something odd only leaves its own value unread."""
    for rule in rules:
        try:
            for code, read, finding in rule(*facts):
                if finding:
                    r["findings"][code] = finding
                if read:
                    r["checked"].add(code)
        except Exception:                          # noqa: BLE001
            continue
    return r


def unread(name: str, outcome: str) -> dict:
    """A device smartctl lists that gave no reading: denied, timeout, failed or skipped."""
    return _reading("smartctl", name=name, number=device_number(name), outcome=outcome)


_DAMAGED = "SMART (%s) Structure.* error: invalid SMART checksum"


def judge_smart(name: str, j: dict, admin: bool = True, ssd: bool | None = None, began: float | None = None) -> dict:
    """smartctl's answer (-a --json=o) for one device. admin: asked with administrator rights; ssd: whether Windows says
    it is one, for when the drive's answer doesn't."""
    j = as_dict(j)
    tool = as_dict(j.get("smartctl"))
    said = " ".join(words_of(m.get("string")) for m in dicts(tool.get("messages")))
    printed = tool.get("output") if isinstance(tool.get("output"), list) else []
    protocol = words_of(as_dict(j.get("device")).get("protocol")).upper()
    nv = as_dict(j.get("nvme_smart_health_information_log"))
    rotation = number(j.get("rotation_rate"))
    hours = number(as_dict(j.get("power_on_time")).get("hours"))
    hours = hours if hours is not None and hours < 300_000 else None      # (over 30 years: another unit, or nonsense)
    passed = as_dict(j.get("smart_status")).get("passed")
    attrs = dicts(as_dict(j.get("ata_smart_attributes")).get("table"))

    def damaged(what: str) -> bool:                         # (smartctl says so in its text only, and shows the numbers)
        return any(isinstance(ln, str) and re.search(_DAMAGED % what, ln, re.I) for ln in printed)
    f = SimpleNamespace(
        nv=nv, attrs=attrs, hours=hours, scsi=protocol == "SCSI",
        ssd=True if nv or protocol == "NVME" else rotation == 0 if rotation is not None else ssd,
        # smartctl's own guess from the attributes, when the drive's verdict didn't come through
        guess="based on an attribute check" in said.lower(),
        # What it finds counts, but it can't say that all is well: a SATA disk read without administrator rights (Windows'
        # word as the verdict, and no limits or self-tests), or a USB enclosure that answers "OK" for itself
        part=protocol == "ATA" and not admin or protocol == "SCSI" and hours is None
        and not as_dict(j.get("scsi_error_counter_log")),
        whole=not damaged("Attribute Data|Attribute Thresholds"),
        tests_whole=not damaged("(Extended )?Self-test Log"))
    r = _judge(_reading("smartctl", name=name, number=device_number(name), ids=_own_ids(j), began=began,
                        model=words_of(j.get("model_name")) or words_of(j.get("scsi_model_name"))
                        or words_of(j.get("model_family")), serial=words_of(j.get("serial_number")),
                        size=number(as_dict(j.get("user_capacity")).get("bytes")),
                        ssd=f.ssd, hours=hours, used=number(nv.get("percentage_used"))),
               (_verdict, _critical, _counts, _cable, _self_test, _below_limit, _worn, _hot), j, f)
    temp = number(as_dict(j.get("temperature")).get("current"))
    r["temp"] = temp if temp and temp < 150 else None
    r["answered"] = not f.part and (isinstance(passed, bool) or number(nv.get("critical_warning")) is not None)
    r["full"] = not f.part and bool(r["checked"] & {"verdict", "critical"}) and (
        bool(nv) or f.scsi or bool(attrs) and f.whole)
    if int(number(tool.get("exit_status")) or 0) & 3:       # it couldn't open or identify the device
        r.update(checked=set(), answered=False, full=False)
    return r


def _own_ids(j: dict) -> dict:
    """What the drive itself says it is (smartctl asks it; Windows may show its enclosure's serial and id)."""
    def whole(x):
        return x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else None
    out = {"sn": norm(j.get("serial_number"))}
    w = as_dict(j.get("wwn"))
    naa, oui, uid = (whole(w.get(k)) for k in ("naa", "oui", "id"))
    if None not in (naa, oui, uid):
        out["wwn"] = norm(f"{naa:x}{oui:06x}{uid:09x}")
    elif isinstance(j.get("logical_unit_id"), str):         # (SAS)
        out["wwn"] = norm(re.sub(r"^0x", "", j["logical_unit_id"]))
    e = as_dict(next(iter(dicts(j.get("nvme_namespaces"))), {}).get("eui64"))
    oui, ext = whole(e.get("oui")), whole(e.get("ext_id"))
    if None not in (oui, ext):
        out["eui"] = norm(f"{oui:06x}{ext:010x}")
    return {k: v for k, v in out.items() if v}


def _verdict(j, f):
    passed = as_dict(j.get("smart_status")).get("passed")
    if not isinstance(passed, bool):
        return
    if f.guess:                                             # (only another guess, or the drive itself, takes it back)
        yield "guess", f.whole, None if passed else {"level": FAILING}
    elif passed:
        yield "verdict", not f.part, None
        yield "guess", not f.part, None
    elif not number(f.nv.get("critical_warning")):          # (NVMe: its critical warning says why)
        yield "verdict", True, {"level": FAILING}


def _critical(j, f):
    bits = number(f.nv.get("critical_warning"))
    if bits is not None:
        yield "critical", True, {"level": FAILING, "n": bits} if bits else None


def _attr(f, i: int, word: str):
    """(smartctl's name for it, its count) of a SMART attribute, by number and by that name: some drives use the number
    for something else."""
    for a in f.attrs:
        name = words_of(a.get("name")).lower()
        if number(a.get("id")) == i and (not word or not name or word in name):
            raw = as_dict(a.get("raw"))
            # some drives pack several numbers into one value; smartctl's text starts with the count
            m = re.match(r"\s*(\d{1,18})(?=[\s/]|$)", raw["string"]) if isinstance(raw.get("string"), str) else None
            return name, int(m.group(1)) if m else number(raw.get("value"))
    return "", None


def _counts(j, f):
    for i, word, code in ((5, "", "realloc"), (197, "pending", "pending"), (198, "uncor", "offline"),
                          (187, "uncor", "uncorrect"), (184, "end-to-end", "endtoend")):
        name, n = _attr(f, i, word)
        if n is None:
            continue
        if code in ("uncorrect", "endtoend") and n > 0xFFFF:
            n = int(n) & 0xFFFF                             # (several numbers in one, the count last)
        now_unreadable = code in ("pending", "offline")
        wrong = now_unreadable and (n >= 1 << 31 or 0xFFC0 <= n <= 0xFFFF)      # (a counter that went below zero)
        # on an SSD, or in a count of all there ever were, a high number isn't that bad
        many = n > 100 and (code == "realloc" or now_unreadable and not f.ssd and not wrong
                            and not name.startswith("total"))
        sure = code == "realloc" or f.ssd is not None       # (else what's known of the drive decides: _apply)
        yield code, f.whole, {"level": FAILING if many and sure else WARNING, "n": n,
                              **({"if_hdd": True} if many and not sure else {}),
                              **({"wrong": True} if wrong else {})} if n else None
    n = number(f.nv.get("media_errors"))
    if n is not None:
        yield "media", True, {"level": WARNING, "n": n} if n else None
    n = number(j.get("scsi_grown_defect_list"))
    if n is not None:
        yield "grown", True, {"level": WARNING, "n": n} if n else None
    log = as_dict(j.get("scsi_error_counter_log"))
    sums = [number(as_dict(log.get(k)).get("total_uncorrected_errors")) for k in ("read", "write", "verify")]
    sums = [n for n in sums if n is not None]
    if sums:
        yield "unfixed", True, {"level": WARNING, "n": sum(sums)} if sum(sums) else None


def _cable(j, f):
    n = _attr(f, 199, "crc")[1]
    if n is not None:                                        # (whether it's rising is worked out when merging)
        yield "crc", f.whole, {"level": NOTE, "n": n} if n else None


def _tests(j) -> list[tuple]:
    """The drive's self-test log, newest first: (covered the whole drive, passed / failed / neither, hours)."""
    log = as_dict(j.get("ata_smart_self_test_log"))
    log = as_dict(log.get("extended")) or as_dict(log.get("standard"))
    out = []
    for e in dicts(log.get("table")):
        kind, how = number(as_dict(e.get("type")).get("value")), number(as_dict(e.get("status")).get("value"))
        if kind is not None and how is not None:
            how = int(how) >> 4
            out.append((int(kind) & 0x7f == 2, True if how == 0 else False if 3 <= how <= 8 else None,
                        number(e.get("lifetime_hours"))))
    for e in dicts(as_dict(j.get("nvme_self_test_log")).get("table")):
        kind, how = (number(as_dict(e.get(k)).get("value")) for k in ("self_test_code", "self_test_result"))
        if kind is not None and how is not None:
            out.append((kind == 2, True if how == 0 else False if how in (5, 6, 7) else None,
                        number(e.get("power_on_hours"))))
    return out


def _self_test(j, f):
    """Failed self-tests that no later test of the whole drive has passed. A short test that passes, one that was
    stopped or still runs, or an emptied log says nothing about them."""
    failed = []
    for whole, passed, at in _tests(j):
        if whole and passed:
            if not failed:
                yield "selftest", f.tests_whole, None
            break
        if passed is False:
            failed.append(at)
    if not failed:
        return
    # one from long ago only warns, when everything needed to say so was read
    age = 0                                                 # (a log ahead of the drive's own hours can't say)
    if f.hours is not None and failed[0] is not None:
        age = f.hours - failed[0]
        if not f.nv and f.hours > 0xFFFF:                   # (a hard disk's log starts again there)
            age = age % 0x10000 if age % 0x10000 < 0x10000 - 1000 else 0
    waiting = any(_attr(f, i, w)[1] for i, w in ((197, "pending"), (198, "uncor")))
    old = age > 1000 and not waiting and (bool(f.nv) or bool(f.attrs) and f.whole)
    yield "selftest", True, {"level": WARNING if old else FAILING, "n": len(failed), "hours": failed[0]}


def _below_limit(j, f):
    for a in f.attrs:
        i, limit = number(a.get("id")), number(a.get("thresh"))
        # 0 and 255 are no real limits; 190 and 194 are temperatures
        if i is None or i in (190, 194) or limit is None or not 1 <= limit <= 253:
            continue
        level = FAILING if as_dict(a.get("flags")).get("prefailure") is True else WARNING
        value = number(a.get("value"))
        # (one that only counts age and is still where it started was never any better: its limit is the odd one)
        fresh = level == WARNING and value in (100, 200, 253) and value == number(a.get("worst"))
        low = a.get("when_failed") == "now" and not fresh
        said = words_of(a.get("name")) or f"attribute {int(i)}"
        yield f"attr{int(i)}", f.whole, {"level": level, "name": said} if low else None


def _worn(j, f):
    n = number(f.nv.get("percentage_used"))
    if n is not None:
        yield "worn", True, {"level": WARNING, "n": n} if n >= 90 else None


def _hot(j, f):
    t = as_dict(j.get("temperature"))
    now, limit = number(t.get("current")), number(t.get("op_limit_max"))
    if now is None or now >= 150:
        return
    limit = 55 if not f.ssd else limit if limit is not None and 40 <= limit <= 110 else 70
    yield "hot", True, {"level": WARNING, "n": now} if now >= limit else None


_HEALTH = {"0": 0, "healthy": 0, "1": 1, "warning": 1, "2": 2, "unhealthy": 2}
_BROKEN = {5: "Predictive Failure", 7: "Non-Recoverable Error", 53252: "Failed Media", 53272: "Device Hardware Error"}
_LOST = {12: "No Contact", 13: "Lost Communication"}
_OTHER = {1, 2, 3, 4, 6, 8, 9, 10, 11, 14, 15, 16, 17, 18, 19, 53253, 53254, 53255, 53256, 53269, 53270, 53271, 53273,
          53274, 53276, 53277, 53285, 53286}


def judge_windows(d: dict, began: float | None = None) -> dict:
    """What Windows says about one disk (smart.py's script asks for these fields)."""
    d = as_dict(d)
    n = str(d.get("id"))
    n = int(n) if re.fullmatch(r"\d{1,4}", n) else None
    model, media = words_of(d.get("model")), number(d.get("media"))
    health = d.get("health")
    health = None if isinstance(health, bool) else _HEALTH.get(str(health).strip().lower())
    ops = [int(x) for x in re.findall(r"\d{1,6}", d["ops"])] if isinstance(d.get("ops"), str) else []
    letters = d.get("letters")
    letters = [c for c in letters if isinstance(c, str) and re.fullmatch(r"[A-Za-z]", c)] if isinstance(
        letters, (str, list)) else []
    r = _reading("windows", name=f"Disk {n}" if n is not None else "", number=n, model=model,
                 serial=words_of(d.get("serial")), size=number(d.get("size")) or None, began=began,
                 ssd={3: False, 4: True, 5: True}.get(media), hours=number(d.get("hours")) or None)
    temp = number(d.get("temp"))
    r["temp"] = temp if temp and temp < 150 else None
    uid = re.sub(r"(?i)^(eui|naa|uuid)\.", "", words_of(d.get("uid")))
    r.update(health=health, bus=number(d.get("bus")), letters=letters, win={"uid": norm(uid), "sn": norm(r["serial"])},
             virtual=number(d.get("bus")) in VIRTUAL_BUS or bool(VIRTUAL_MODEL.search(model)))
    return _judge(r, (_windows_health, _windows_counters), d, SimpleNamespace(health=health, ops=ops, ssd=r["ssd"]))


def _windows_health(d, f):
    lost = next((_LOST[o] for o in f.ops if o in _LOST), None)
    if f.health == 2:
        yield "health", True, {"level": FAILING}
    elif f.health == 1 or lost:                             # (what Windows can't reach, it hasn't read)
        yield "health", f.health is not None and not lost, {"level": WARNING, **({"why": lost} if lost else {})}
    elif f.health == 0:
        yield "health", True, None
    broken = next((_BROKEN[o] for o in f.ops if o in _BROKEN), None)
    known = bool(f.ops) and all(o in _OTHER or o in _BROKEN for o in f.ops)
    yield "hardware", known, {"level": FAILING, "why": broken} if broken else None


COUNTERS = ("errors", "wear", "hot")        # Windows' own, for administrators only: used for what SMART didn't read


def _windows_counters(d, f):
    for code, at_least in (("errors", 1), ("wear", 90)):
        n = number(d.get(code))
        if n is not None:
            yield code, True, {"level": WARNING, "n": n} if n >= at_least else None
    temp = number(d.get("temp"))
    if temp and temp < 150:
        yield "hot", True, {"level": WARNING, "n": temp} if temp >= (70 if f.ssd else 55) else None


# ---------------------------------------------------------------------------- which drive is which

def _far(a, b) -> bool:
    """Two known sizes that aren't the same drive's."""
    return bool(a and b) and abs(a - b) > 0.01 * max(a, b)


def _same_number(w: dict, s: dict) -> bool:
    """Is a device smartctl calls /dev/sdX the disk Windows gives that number?"""
    if w["number"] is None or w["number"] != s["number"] or _far(w["size"], s["size"]):
        return False
    theirs = w["win"]["uid"]
    own = [s["ids"][k] for k in ("wwn", "eui") if k in s["ids"]]
    # another worldwide id is another drive; in a USB enclosure it's the enclosure's
    return w["bus"] == USB or not own or theirs in own or not any(len(theirs) == len(o) for o in own)


def _together(readings: list[dict]) -> dict:
    """Several readings of one drive as one: the worst of what each found, and each fact from the first that has it. One
    that makes the drive younger than another does read nothing (a second path can answer all zeros)."""
    age = max((r["hours"] for r in readings if r["hours"] is not None), default=None)
    one = {**readings[0], "findings": {}, "checked": set(), "answered": False, "full": False, "hours": age,
           "began": min((r["began"] for r in readings if r["began"] is not None), default=None)}
    for r in readings:
        one.update({k: r[k] for k in ("ids", "model", "serial", "size", "ssd", "temp", "used")
                    if one[k] in (None, "", {}) and r[k] is not None})
        if r["hours"] is None or r["hours"] >= age - 24:
            one["checked"] |= r["checked"]
            one.update({k: one[k] or r[k] for k in ("answered", "full")})
        for code, f in r["findings"].items():
            if code not in one["findings"] or RANK[f["level"]] > RANK[one["findings"][code]["level"]]:
                one["findings"][code] = f
    return one


def _join(win: list[dict], smart: list[dict]) -> list[dict]:
    """One check's disks: what Windows says of each, with what smartctl read from it."""
    listed: dict = {}
    for i, w in enumerate(win):                             # (Windows can list a disk twice)
        listed.setdefault((w["number"], *w["win"].values()) if w["number"] is not None else i, []).append(w)
    disks = [{"win": _together(same), "smart": []} for same in listed.values()]
    left = []
    for s in smart:
        d = next((d for d in disks if not d["smart"] and _same_number(d["win"], s)), None)
        d["smart"].append(s) if d else left.append(s)
    for s in left:
        if s["outcome"] != "read":
            continue
        ids = set(s["ids"].values())
        near = [d for d in disks if d["win"] and not any(o["ids"] for o in d["smart"])
                and ids & set(d["win"]["win"].values()) and not _far(d["win"]["size"], s["size"])]
        again = [d for d in disks if any(o["ids"].get("sn") and o["ids"] == s["ids"] for o in d["smart"])]
        if len(again) == 1:                                 # the same drive by another path
            again[0]["smart"].append(s)
        elif len(near) == 1:
            near[0]["smart"].append(s)
        elif s["findings"] or s["checked"] or s["ids"]:
            disks.append({"win": None, "smart": [s]})
    for d in disks:
        read = [s for s in d["smart"] if s["outcome"] == "read"]
        d["one"] = _together(read or d["smart"][:1]) if d["smart"] else None
    return disks


def _other_model(a, b) -> bool:
    return bool(norm(a) and norm(b)) and norm(a) != norm(b)


def _how_sure(d: dict, s: dict) -> int:
    """How surely a disk of this check (d) is a saved one (s): 5 by what the drive itself says it is, 4 by a worldwide
    id, 3 by a serial, 2 when they look the same and neither has any id (_NAMELESS), 1 when only one of them has
    (_LIKE); 0 not, or nothing says so."""
    w, one = d["win"], d["one"] or {}
    own, was = one.get("ids") or {}, s["ids"]
    both = [k for k in ("sn", "wwn", "eui") if own.get(k) and was.get(k)]
    if any(own[k] != was[k] for k in both):
        return 0                                            # whatever else they share: a dock shows its own
    shown, showed = (w or {}).get("win") or {}, s["win"]
    serials = {own.get("sn"), shown.get("sn")} - {None, ""}
    before = {was.get("sn"), showed.get("sn")} - {None, ""}
    if both:                                                # (some drives share a worldwide id: then the serials say)
        return 5 if "sn" in both or serials & before or not (serials and before) else 0
    size = one.get("size") or (w or {}).get("size")
    if _far(size, s.get("size")):
        return 0
    if shown.get("sn") and showed.get("sn") and not serials & before:
        return 0
    world = {own.get("wwn"), own.get("eui"), shown.get("uid")} - {None, ""}
    then = {was.get("wwn"), was.get("eui"), showed.get("uid")} - {None, ""}
    if w and not own and USB in (w.get("bus"), s.get("bus")) and _other_model(w["model"], s.get("win_model")):
        return 0                                            # (a dock's own serial and id, with another disk in it)
    if world & then:
        return 4
    if serials & before:
        return 3
    if (world or serials) and (then or before):
        return 0
    names = {norm(one.get("model")), norm((w or {}).get("model"))} - {""}
    alike = names & {norm(s["model"]), norm(s.get("win_model"))}
    return 0 if not alike else _LIKE if world or serials or then or before else _NAMELESS


_LIKE, _NAMELESS = 1, 2


def _place(x: dict):
    """Windows' number for a disk, or smartctl's name for one that has none."""
    return x["number"] if x.get("number") is not None else x.get("name") or None


def _match(disks: list[dict], saved: list[dict], other) -> dict[int, int]:
    """Which saved disk each disk is, one to one, the surest first. Between several that look the same, the one in
    the same place (that was there last time); when that doesn't settle it either, none (the saved one then keeps a row
    of its own). other(d, s): could one that only looks the same be another drive?"""
    here = [_place(d["win"] or d["one"]) for d in disks]
    sure = {(i, j): _how_sure(d, s) for i, d in enumerate(disks) for j, s in enumerate(saved)}
    sure = {(i, j): 0 if other(disks[i], saved[j]) else n for (i, j), n in sure.items()}
    pairs: dict[int, int] = {}
    for level in (5, 4, 3, _NAMELESS, _LIKE):
        edges = {e for e, n in sure.items() if n == level}
        while True:
            edges = {(i, j) for i, j in edges if i not in pairs and j not in pairs.values()}
            alone = [e for e in edges if not any((e[0] == o[0]) != (e[1] == o[1]) for o in edges)]
            same = [e for e in edges if here[e[0]] is not None and here[e[0]] == _place(saved[e[1]])]
            there = [e for e in same if not saved[e[1]].get("missing")]
            same, there = ([e for e in x if not any((e[0] == o[0]) != (e[1] == o[1]) for o in x)] for x in (same, there))
            pick = next(iter(sorted(alone) or sorted(same) or sorted(there)), None)
            if pick is None:
                break
            pairs[pick[0]] = pick[1]
    return pairs


def _same(disks: list[dict], s: dict) -> int | None:
    """Which of these disks a saved one is, when that's clear: the surest, and between equals the one in its place."""
    sure = [_how_sure(d, s) for d in disks]
    best = [i for i, n in enumerate(sure) if n and n == max(sure)]
    if len(best) > 1:
        best = [i for i in best if _place(disks[i]["win"] or disks[i]["one"]) == _place(s)]
    return best[0] if len(best) == 1 else None


# ---------------------------------------------------------------------------- from one check to the next

def blank() -> dict:
    return {"v": VERSION, "ids": {}, "win": {}, "by": "", "number": None, "name": "", "model": "", "serial": "",
            "size": None, "findings": {}, "seen": {}}


def valid(s) -> bool:
    """Can a saved state be used? (One that can't is read like a row from before there were any.)"""
    return (isinstance(s, dict) and s.get("v") == VERSION and all(k in s for k in blank())
            and all(isinstance(s[k], dict) for k in ("ids", "win", "findings", "seen"))
            and all(":" in k and isinstance(f, dict) and f.get("level") in RANK and number(f.get("at")) is not None
                    and all(_moment(f.get(x)) for x in ("at", "rose", "unread"))
                    and all(f.get(x) is None or number(f[x]) is not None for x in ("n", "hours"))
                    for k, f in s["findings"].items())
            and all(isinstance(v, str) for k in ("ids", "win") for v in s[k].values())
            and all(number(v) is not None for v in s["seen"].values())
            and all(isinstance(s[k], str) for k in ("by", "name", "model", "serial"))
            and all(isinstance(c, str) for c in s.get("letters") or [])
            and all(_moment(s.get(k)) for k in ("smart_at", "tried", "missing", "unseen", "forgotten", "told", "asked"))
            and all(s.get(k) is None or number(s[k]) is not None for k in
                    ("number", "size", "hours", "hours_max", "hours_low", "temp", "used")))


def _as_disk(s: dict) -> dict:
    return {"win": {**s, "model": s.get("win_model") or s["model"]}, "one": s}


def find(saved: list[dict], s: dict) -> int | None:
    """Which of these saved drives s is, when that's clear."""
    return _same([_as_disk(x) for x in saved], s)


def merge(saved: list[dict], win: list[dict] | None, smart: list[dict], t: float, admin: bool = False,
          listed: bool = False) -> list[dict]:
    """The drives after a check, from how they were saved and what was read. win: None when Windows' list couldn't be
    read; listed: whether smartctl's could; admin: with administrator rights."""
    disks = _join(win or [], smart)
    saved = copy.deepcopy(saved)
    # a device that gave no reading and whose name doesn't say which disk it is: it can be any that has none
    lost = any(s["number"] is None and s["outcome"] not in ("read", "denied") for s in smart)

    def here(s: dict, d: dict) -> dict:
        return _here(s, d, t, admin, listed and not lost, win is not None)

    def other(d: dict, s: dict) -> bool:
        """A failure never goes, or moves to another place or a younger drive, because one only looks the same, and a
        new one isn't said of a drive that only looks the same. When neither shows an id, their place says which it is
        (if it was there last time and no other drive looks like it), or that all of it is read again in the new one."""
        bad, sure = _failures(s), _how_sure(d, s)
        shows = [*((d["win"] or {}).get("win") or {}).values(), *((d["one"] or {}).get("ids") or {}).values()]
        if sure == _LIKE and not any(shows) and _failures(here(copy.deepcopy(s), d)) - bad:
            return True                                     # (a failure nobody can say is this one's)
        if not bad or sure > _NAMELESS or not sure:
            return False
        after, moved = here(copy.deepcopy(s), d), _place(d["win"] or d["one"]) != _place(s)
        kept = bad <= _failures(after)
        if sure == _LIKE:
            return moved or not kept or after.get("hours_low") is not None
        moved = moved or bool(s.get("missing")) or any(x is not s and _how_sure(d, x) for x in saved)
        return moved and not (kept and all(after["findings"][k]["at"] == t for k in bad)) or bool(after.get("hours_low"))
    mine = [s for s in saved if not s.get("old")]
    pairs = _match(disks, mine, other)
    before = [mine[pairs[i]] if i in pairs else blank() for i in range(len(disks))]
    alone = [s for j, s in enumerate(mine) if j not in pairs.values()]
    for s in saved:
        if s.get("old"):                                    # (rows from another version: several can be one disk)
            i = _same(disks, s)
            if i is not None and not other(disks[i], s):
                _add_old(before[i], s)
            elif not fold(alone, s):
                alone.append(s)
    out = [here(s, d) for s, d in zip(before, disks)]
    silent = {n for s in smart if s["outcome"] != "read" for n in (s["name"], f"Disk {s['number']}")}
    taken = {d["win"]["number"] for d in disks if d["win"]}
    out += [s for s in (_not_here(s, t, win is not None, admin and listed and s["name"] not in silent, taken)
                        for s in alone) if s]
    return out


def fold(saved: list[dict], old: dict) -> bool:
    """Add what an older version's row says to the saved drive it's about; False when it isn't clear which that is."""
    i = find(saved, old)
    if i is None or (_failures(old) and _place(saved[i]) != _place(old)
                     and _how_sure(_as_disk(saved[i]), old) <= _NAMELESS):
        return False
    _add_old(saved[i], old)
    return True


def _add_old(s: dict, old: dict) -> None:
    if FAILING in _levels(old) and not old.get("unseen"):   # it was there when the older version checked
        for k in ("missing", "unseen", "forgotten", "told"):
            s.pop(k, None)
    for key, f in old["findings"].items():
        if key not in s["findings"] or RANK[f["level"]] > RANK[s["findings"][key]["level"]]:
            s["findings"][key] = dict(f)
    if old.get("smart_at") and not s.get("smart_at"):
        s["smart_at"] = old["smart_at"]


def _here(s: dict, d: dict, t: float, admin: bool, listed: bool, windows: bool) -> dict:
    """A saved disk (or a new one) that this check saw. listed: whether smartctl would have shown it; windows: whether
    Windows answered."""
    w, one = d["win"], d["one"]
    for k in ("missing", "unseen", "forgotten", "told"):
        s.pop(k, None)
    s["findings"] = {k: f for k, f in s["findings"].items() if not k.endswith(":hot")}      # (only ever this moment's)
    s["temp"] = None
    read = bool(one) and one["outcome"] == "read"
    smart = read and one["answered"]
    if w:
        s.update(by="windows", number=w["number"], name=w["name"], win=w["win"], health=w["health"], bus=w["bus"],
                 letters=w["letters"], virtual=w["virtual"], temp=w["temp"], win_model=w["model"],
                 ssd=w["ssd"] if w["ssd"] is not None else s.get("ssd"))
        for k in ("model", "serial", "size"):
            if w[k] and not (s["ids"] and s[k]):            # (what the drive itself said stays)
                s[k] = w[k]
        _apply(s, "windows", w, t, lambda code: code not in COUNTERS or admin, skip=COUNTERS if smart else ())
    else:                                                   # (Windows didn't say, or doesn't list it any more)
        s.update(by="smartctl" if windows else s["by"] or "smartctl", number=one["number"], name=one["name"], health=None)
        if windows:                                         # (what it found can't be read again as long as that's so)
            _apply(s, "windows", _reading("windows"), t, lambda code: code not in COUNTERS)
    if read:
        s["ids"] = {**s["ids"], **one["ids"]}
        s.update({k: one[k] for k in ("model", "serial", "size") if one[k]})
        if one["ssd"] is not None:
            s["ssd"] = one["ssd"]
        # Power-on hours never go back: an answer that says so (all zeros, say) or leaves them out clears nothing,
        # unless the counter really started again, which shows when it moves on from there
        h, low, most = one["hours"], s.pop("hours_low", None), s.get("hours_max") or 0
        sound = not most if h is None else h >= max(most - 24, 1) or bool(low) and h > low
        sound = sound or not most and not any(k.startswith("smartctl:") for k in _failures(s))
        _apply(s, "smartctl", one, t, lambda code: admin, sound=sound)
        if sound:
            if smart:
                s["smart_at"] = t
                for code in COUNTERS:
                    s["findings"].pop(f"windows:{code}", None)
                    s["seen"].pop(f"windows:{code}", None)
            s.update({k: one[k] for k in ("temp", "hours", "used") if one[k] is not None})
            if h is not None:
                s["hours_max"] = max(most, h) if not low else h
        else:
            s["hours_low"] = h
    elif w and w["hours"]:
        s["hours"] = w["hours"]
    if admin and (one["outcome"] in ("read", "denied") if one else listed):
        s["tried"] = t                                      # asked with every right there is
        if not read:
            _apply(s, "smartctl", _reading("smartctl"), t, lambda code: True)
    return s


def _apply(s: dict, source: str, r: dict, t: float, asked, sound: bool = True, skip=()) -> None:
    """What one source found and read again. asked(code): was it asked for the value, with the rights that needs?
    A finding that stays unread although it was gets the time of that (`unread`): the user may then forget it."""
    def newer(f: dict) -> bool:                             # another check read it after this one asked
        return r["began"] is not None and r["began"] < f["at"] <= t
    for code, f in r["findings"].items():
        if code in skip:
            continue
        key = f"{source}:{code}"
        was = s["findings"].get(key)
        new = {**f, "at": t}
        if new.pop("if_hdd", False) and s.get("ssd") is False:
            new["level"] = FAILING
        if code == "crc":
            _rising(new, was, t)
        if was and (not sound or code not in r["checked"] or newer(was)) and RANK[new["level"]] < RANK[was["level"]]:
            continue
        s["findings"][key] = new
    if sound:
        gone = {f"{source}:{c}" for c in r["checked"] - set(r["findings"]) if c not in skip}
        if r["full"] or source == "windows" and {"health", "hardware"} <= r["checked"]:
            gone.add(f"{source}:legacy")
        for key in gone:
            if key not in s["findings"] or not newer(s["findings"][key]):
                s["findings"].pop(key, None)
                s["seen"].pop(key, None)
    for key, f in s["findings"].items():
        src, code = key.split(":", 1)
        if src == source and f["at"] != t and asked(code) and not newer(f):
            f.setdefault("unread", t)


def _rising(new: dict, was: dict | None, t: float) -> None:
    """Cable errors stay counted for good, so the count means nothing until it rises: then a warning for a month."""
    rose = (was or {}).get("rose")
    if was and new["n"] > (was.get("n") or 0):
        rose = t
    if rose is not None and abs(t - rose) < FRESH:
        new.update(level=WARNING, rose=rose)


def _failures(s: dict) -> set[str]:
    return {k for k, f in s["findings"].items() if f["level"] == FAILING}


def _levels(s: dict) -> set[str]:
    return {f["level"] for f in s["findings"].values()}


def _not_here(s: dict, t: float, windows_listed: bool, smart_listed: bool, taken: set) -> dict | None:
    """A saved disk this check didn't see: what's kept of it, or None. It's only gone (missing) when whatever listed it
    before could be asked again and doesn't list it. One that only smartctl ever showed may need an administrator's
    check to be seen again: until then it's just unseen. taken: the numbers of the disks Windows lists."""
    s["findings"] = {k: f for k, f in s["findings"].items() if not k.endswith(":hot")}
    s.update(temp=None, health=None)
    if not s.get("missing") and (windows_listed if s["by"] == "windows" else smart_listed):
        s.update(missing=t, letters=[])
    elif not s.get("missing") and windows_listed:
        s.setdefault("unseen", t)
        s["number"] = None if s["number"] in taken else s["number"]                # (that's another disk now)
    if not (s.get("forgotten") or away(s)) or _levels(s) & {FAILING, WARNING}:
        return s
    return s if abs(t - (s.get("smart_at") or 0)) <= FRESH else None


def away(s: dict) -> float | None:
    """Since when a disk has been gone, as far as can be told: an unseen one when another disk has its number now."""
    return s.get("missing") or (s.get("unseen") if s["number"] is None and device_number(s["name"]) is not None else None)


def listed(s: dict, t: float) -> bool:
    """Is a disk shown? One that's gone is while it was failing, or for a month with a warning. What else is known about
    it is only kept for when it's back."""
    gone, levels = away(s), _levels(s)
    return not s.get("forgotten") and (not gone or FAILING in levels or WARNING in levels and abs(t - gone) < FRESH)


# ---------------------------------------------------------------------------- what the user can do

def _lost(s: dict) -> list[str]:
    """The failing findings that can't be read any more, even with administrator rights."""
    return [k for k, f in s["findings"].items() if f["level"] == FAILING and f.get("unread")]


def not_seen(s: dict) -> bool:
    """Didn't the last check see this disk, although Windows listed the others?"""
    return bool(s.get("missing") or s.get("unseen"))


def can_forget(s: dict | None) -> bool:
    """A disk the last check didn't see with something found on it, or a failing finding that can't be read any more."""
    return bool(s) and not s.get("forgotten") and bool(not_seen(s) and _levels(s) & {FAILING, WARNING} or _lost(s))


def to_forget(r: dict) -> str:
    """What would stop counting, in words."""
    s = r["state"]
    keys = [k for k, f in s["findings"].items() if f["level"] != NOTE] if not_seen(s) else _lost(s)
    return "; ".join(_dated(k, s["findings"][k], r["at"]) for k in keys)


def forget(s: dict, t: float) -> None:
    """A disk that's gone stops counting (what's known of it counts again if it comes back); on one that's there,
    the failing findings nothing can read any more go."""
    if not_seen(s):
        s["forgotten"] = t
        return
    for key in _lost(s):
        del s["findings"][key]
        s["seen"].pop(key, None)
        if key.startswith("smartctl:"):
            s["smart_at"] = None                            # (SMART never said it was fine)


def _hidden(s: dict, key: str) -> bool:
    f = s["findings"][key]
    return f["level"] == WARNING and s["seen"].get(key, -1) >= (f.get("n") or 1)


def _said_again(s: dict, key: str) -> bool:
    """What an earlier version's row said isn't repeated beside what this one found itself in the same source."""
    source, code = key.split(":", 1)
    return code == "legacy" and any(k != key and k.startswith(source + ":") and RANK[f["level"]] >= RANK[
        s["findings"][key]["level"]] for k, f in s["findings"].items())


def warnings(s: dict | None) -> list[str]:
    """The warnings shown for a disk (not the ones the user has seen)."""
    return [k for k, f in s["findings"].items() if f["level"] == WARNING and not _hidden(s, k)] if s else []


def mark_seen(s: dict) -> bool:
    """Hide this disk's warnings until a number rises. A failing finding can't be hidden."""
    keys = warnings(s)
    for k in keys:
        s["seen"][k] = (s["findings"][k].get("n") or 1) + (4 if k.split(":")[1] in ("worn", "wear") else 0)
    return bool(keys)


# ---------------------------------------------------------------------------- in words

# kind: what's shown for it, and its colour (theme.current["status"])
LOOK = {"failing": ("Failing", "corrupt"), "warning": ("Keep an eye on it", "suspect"),
        "missing": ("Not connected", "pending"), "unknown": ("Couldn't be checked", "pending"),
        "basic": ("Basic check only", "pending"), "ok": ("OK", "ok")}
_SAVED = {"failing": "failing", "warning": "warning", "ok": "healthy", "basic": "healthy"}   # earlier versions' words


def look(r: dict) -> tuple[str, str]:
    """(words, colour) for a drive's status, the same everywhere. What pauses replacements is always red."""
    if r["status"] == FAILING and r.get("kind") == "missing":
        return "Failing, not connected", "corrupt"
    said, colour = LOOK.get(r.get("kind"), LOOK["unknown"])
    return said, "corrupt" if r["status"] == FAILING else colour


def counts(rows: list[dict]) -> list[tuple[str, str, int]]:
    """How many drives have each status: (words, colour, how many), the worst first."""
    n: dict = {}
    for r in rows:
        n[look(r)] = n.get(look(r), 0) + 1
    return [(said, colour, k) for (said, colour), k in n.items()]


def level(s: dict) -> str | None:
    if s.get("forgotten"):
        return None
    if any(f["level"] == FAILING for f in s["findings"].values()):
        return FAILING
    return WARNING if warnings(s) else None


def kind(s: dict, t: float) -> str:
    if s.get("missing"):
        return "missing"
    if level(s):
        return level(s)
    if s.get("smart_at") and abs(t - s["smart_at"]) <= FRESH:
        return "ok"
    if s.get("health") is not None:                         # (a warning from Windows only gets here once it was seen)
        return "ok" if s.get("virtual") else "basic"
    return "unknown"


def status(s: dict, t: float) -> str:
    """The word saved with a row, one of the four every version knows."""
    if s.get("missing"):
        return "failing" if level(s) == FAILING else "unknown"
    return _SAVED.get(kind(s, t), "unknown")


_BITS = ((1, "its spare capacity is used up"), (2, "its temperature is outside its limits"),
         (4, "it's no longer reliable"), (8, "it has gone read-only"), (16, "its power-loss protection failed"),
         (32, "its persistent memory failed"))
_TEXT = {"realloc": ("{n:,} reallocated sector", "{n:,} reallocated sectors"),
         "pending": ("{n:,} pending (unreadable) sector", "{n:,} pending (unreadable) sectors"),
         "offline": ("{n:,} offline-uncorrectable sector", "{n:,} offline-uncorrectable sectors"),
         "uncorrect": ("{n:,} error it couldn't correct", "{n:,} errors it couldn't correct"),
         "endtoend": ("{n:,} end-to-end error", "{n:,} end-to-end errors"),
         "media": ("{n:,} NVMe media error", "{n:,} NVMe media errors"),
         "grown": ("{n:,} grown defect", "{n:,} grown defects"),
         "unfixed": ("{n:,} uncorrected error", "{n:,} uncorrected errors"),
         "errors": ("{n:,} uncorrected read error", "{n:,} uncorrected read errors")}


def text(key: str, f: dict) -> str:
    """A finding in a few words."""
    code, n, bad = key.split(":", 1)[1], f.get("n"), f["level"] == FAILING
    if code in _TEXT and n is not None:
        said = _TEXT[code][n != 1].format(n=n)
        return f"a count that can't be right: {said}" if f.get("wrong") else said
    if code == "crc" and n is not None:
        return f"{n:,} cable (interface CRC) error{'' if n == 1 else 's'}" + ("" if f["level"] == NOTE else ", rising")
    if code == "verdict":
        return "SMART says it's failing (its own health check failed)"
    if code == "guess":
        return "its SMART values say it's failing"
    if code == "critical":
        why = [w for bit, w in _BITS if int(n or 0) & bit]
        return "NVMe critical warning: " + (", ".join(why) or f"code {n}")
    if code == "selftest":
        return "failed its self-test" + (f" at {f['hours']:,} h" if number(f.get("hours")) is not None else "")
    if code == "worn":
        return f"{n}% of its rated life used"
    if code == "wear":
        return f"{n}% worn, Windows says"
    if code == "hot":
        return f"running hot ({n} C)"
    if code == "health":
        return ("Windows reports it's unhealthy" if bad else "Windows reports a warning") + (
            f" ({f['why']})" if f.get("why") else "")
    if code == "hardware":
        return f"Windows reports '{f.get('why')}'"
    if code == "legacy":
        return str(f.get("text") or "found by an earlier version")
    return f"{f.get('name') or code} has reached the maker's failure limit"


REPLACE = "Copy what's on it to another drive, then replace it."
SPACES = "Back up what's on it, then find out which of its drives needs replacing (see Windows' Storage Spaces settings)."
POOL = "Back up what's on it. The program that made this pool or virtual disk can say what's wrong with it."
AS_ADMIN = ("quit FrameMedic (right-click its icon near the clock), start it again with Run as administrator, "
            "and choose Check now")


def _pool(s: dict) -> str:
    """What to do about a failing pool or virtual disk; "" for a real drive."""
    if not s.get("virtual"):
        return ""
    return SPACES if number(s.get("bus")) == 16 or "storage space" in s["model"].lower() else POOL


def advice(key: str, f: dict, pool: str = "") -> str:
    """What to do about a finding on a drive. pool: what to do when a pool or virtual disk is failing (see _pool)."""
    code, n, bad = key.split(":", 1)[1], f.get("n"), f["level"] == FAILING
    if code == "critical" and n == 2:
        return ("It's far too hot, or its sensor is wrong. Improve its cooling: this ends when the drive says it's back "
                "to normal.")
    if code == "selftest":
        return ("Copy what's on it to another drive first." if bad else "It failed long ago: keep a backup.") + (
            " A full (extended) self-test that passes ends this: run one with the drive maker's tool, or with smartctl "
            "-t long.")
    if bad:
        return pool or REPLACE
    if f.get("wrong"):
        return "Some drives' counters go below zero and then show this. Keep a backup, and watch its other values."
    if code == "crc" and f["level"] == WARNING:
        return "Errors between the drive and the PC are going up. Reseat or replace its cable."
    if code == "crc":
        return "Usually the cable or its plug, not the drive. The count never goes down: it only matters if it rises."
    if code in ("realloc", "grown"):
        return "It replaced bad spots with spare ones. Fine while the number stays the same; keep a backup."
    if code in ("pending", "offline"):
        return "It can't read these spots now, so files on them may be damaged. Keep a backup and watch the number."
    if code in ("worn", "wear"):
        return ("It's past its rated life." if (n or 0) >= 100 else "Little of its rated life is left.") + (
            " Plan to replace it, and keep a backup.")
    if code == "hot":
        return "Give it more air. Heat shortens a drive's life."
    return "Keep a backup of what's on it, and watch whether this gets worse."


def size_words(n) -> str:
    """A size as it's printed on the drive (16 TB)."""
    n = number(n) or 0
    for unit, by in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6)):
        if n >= by:
            return f"{n / by:.1f}".removesuffix(".0") + " " + unit
    return ""


def _day(t: float) -> str:
    return fmt_ts(t, with_time=False)


def _dated(key: str, f: dict, at: float) -> str:
    """A finding's words, with the day it was read when that wasn't in the check at `at`."""
    return text(key, f) + ("" if f["at"] == at or f.get("undated") else f" (read {_day(f['at'])})")


# the most serious first (a maker's limit comes between these: see _serious)
_ORDER = ("verdict", "critical", "health", "hardware", "guess", "selftest", "pending", "offline", "uncorrect",
          "endtoend", "media", "unfixed", "grown", "realloc", "errors", "", "legacy", "worn", "wear", "hot", "crc")


def _serious(key: str) -> tuple:
    code = key.split(":", 1)[1]
    return _ORDER.index(code if code in _ORDER else ""), key


def _counting(s: dict) -> list[str]:
    """The findings that count for a disk, the worst first."""
    bad = [k for k, f in s["findings"].items() if f["level"] == FAILING]
    return [k for keys in (bad, warnings(s)) for k in sorted(keys, key=_serious) if not _said_again(s, k)]


def what_found(s: dict, at: float) -> str:
    """What's wrong with a disk; "" for nothing."""
    return "; ".join(_dated(k, s["findings"][k], at) for k in _counting(s))


def _seen_before(s: dict, at: float) -> str:
    """The warnings the user has seen, in words."""
    return "; ".join(_dated(k, s["findings"][k], at) for k in sorted(s["findings"], key=_serious)
                     if _hidden(s, k) and not _said_again(s, k))


def findings(r: dict) -> list[tuple[str, str, str]]:
    """Everything known about a drive as (what, what to do, level), the worst first: also what doesn't count, which
    is a note or a warning the user has seen."""
    s, out = r["state"], []
    first = _counting(s)
    rest = sorted((k for k in s["findings"] if k not in first and not _said_again(s, k)),
                  key=lambda k: (-RANK[s["findings"][k]["level"]], _serious(k)))
    for k in first + rest:
        f = s["findings"][k]
        seen_it = " (you've seen this)" if k in rest and f["level"] == WARNING else ""
        out.append((_dated(k, f, r["at"]) + seen_it, "" if s.get("missing") else advice(k, f, _pool(s)),
                    NOTE if k in rest else f["level"]))
    return out


def warning_advice(r: dict) -> str:
    """What to do about a drive that needs watching, for a short notice."""
    keys = _counting(r["state"]) if r.get("state") else []
    if len(keys) == 1:
        return advice(keys[0], r["state"]["findings"][keys[0]], _pool(r["state"]))
    return "Drives says what to do about each." if keys else "Back up what's on it."


def summary(r: dict) -> str:
    """What was found on a drive, in one line, or how much was checked."""
    found, seen_it = what_found(r["state"], r["at"]), _seen_before(r["state"], r["at"])
    return found[:1].upper() + found[1:] or (f"Nothing new. You've seen: {seen_it}" if seen_it else {
        "ok": "No problems", "basic": "No problems in Windows' basic check"}.get(r["kind"], NOT_SAID))


NOT_SAID = "Windows doesn't say how it is"


def smart_read(r: dict) -> str:
    """When SMART was last read from a drive."""
    s = r["state"]
    if s.get("smart_at"):
        return fmt_ts(s["smart_at"])
    return "-" if s.get("virtual") else "Can't be read" if s.get("tried") else "Never"


def needs_admin(r: dict) -> bool:
    """Would an administrator's check tell more about this drive? Not when SMART was read in the last 30 days, or when
    such a check already couldn't read it."""
    s = r.get("state") or {}
    read, tried = s.get("smart_at") or 0, s.get("tried") or 0
    return bool(s) and not s.get("virtual") and not away(s) and abs(r["at"] - read) > FRESH and tried <= read


def pausing(sm: dict) -> tuple[bool, str]:
    """(does a failing drive pause replacements with these settings, that in words)."""
    if not sm.get("enabled", True):
        return False, "replacements carry on (drive checks are switched off in Settings > Integrity)"
    if not sm.get("pause_replacements_if_failing", True):
        return False, "replacements carry on (pausing them is switched off in Settings > Replacement)"
    return True, "replacements and automatic deletions are paused"


def how_bad(r: dict) -> str:
    """The rest of a sentence about a failing drive."""
    s = r.get("state") or {}
    return ("was failing and isn't connected any more" if s.get("missing") else
            "was failing and wasn't seen by the last check" if s.get("unseen") else "is failing")


def _failing(r: dict) -> list[tuple[str, dict]]:
    found = (r.get("state") or {}).get("findings") or {}
    return [(k, f) for k, f in found.items() if f["level"] == FAILING] if r["status"] == FAILING else []


def what_clears_it(r: dict, smartctl: bool = True, admin: bool = False) -> str:
    """How a failing drive stops counting when the next check alone can't do that; "" otherwise. smartctl: is it there
    to use? admin: does FrameMedic run as administrator?"""
    bad, check = _failing(r), "choose Check now" if admin else AS_ADMIN
    if not bad:
        return ""
    if r.get("id", 0) is None:                              # (nothing can be forgotten before this version's own check)
        return "An earlier version found this: choose Check now."
    if r["state"].get("missing"):
        return "If it's gone for good, choose Forget this disk."
    if r["state"].get("unseen"):
        return ("This check couldn't see it. If it's gone for good, choose Forget this disk. If it's still in this PC, "
                f"{check}.")
    lost = [k for k, f in bad if f.get("unread")]
    if lost:
        rest = [k for k, _f in bad if k not in lost]
        return ("This can't be read again: if you know the drive is fine, choose Forget this finding." if not rest else
                "Part of this can't be read again: if you know that's fixed, choose Forget this finding. The drive counts "
                "as failing until " + ("Windows calls it healthy." if all(k.startswith("windows:") for k in rest) else
                                       "the rest is read as fine."))
    old = [k for k, f in bad if k.startswith("smartctl:") and f["at"] != r["at"]]
    if old and not any(k == "smartctl:realloc" for k, _f in bad):      # (that count never goes down)
        return ("It counts as failing until Windows calls it healthy and a new SMART reading is fine: " if any(
            k.startswith("windows:") for k, _f in bad) else "Only a new SMART reading can clear this: ") + (
            "" if smartctl else "choose smartctl.exe in Settings > App > Tools, ") + check + "."
    return ""


def what_ends_it(r: dict, smartctl: bool = True, admin: bool = False) -> str:
    """What to do about a failing drive, which ends the pause it causes; "" for one that isn't failing."""
    s = r.get("state") or {}
    do = [] if s.get("missing") else [advice(k, f, _pool(s)) for k, f in _failing(r)]
    return " ".join(x for x in (REPLACE if REPLACE in do else do[0] if do else "",
                                what_clears_it(r, smartctl, admin)) if x)


def name(s: dict) -> str:
    """What a drive is called: by Windows' number, or as whatever listed it called it."""
    n = f"Disk {s['number']}" if s.get("number") is not None and not s.get("old") else s.get("name") or "Disk"
    return n + (" (not connected)" if s.get("missing") else "")


def model_name(s: dict) -> str:
    """A drive's model without what Windows puts around it, and not longer than real ones are."""
    m = re.sub(r"^ATA\s+|[\s_]+$", "", s.get("model") or "")
    return m if len(m) <= 60 else m[:59] + "\u2026"


def title(r: dict) -> str:
    """What a drive is called in a sentence: its number, letters and model, or for one that's gone its model and the
    end of its serial. For the window only: the log leaves models and serials out."""
    s = r.get("state")
    if not s:
        return f"Drive {r.get('model') or r.get('disk')}"
    model = model_name(s)
    if away(s):
        serial = re.sub(r"[^0-9A-Za-z]", "", s["serial"])[-4:]
        return (model or name({**s, "missing": None})) + (f" (serial ending {serial})" if serial else "")
    more = [f"{c}:" for c in s.get("letters") or [] if isinstance(c, str)] + ([model] if model else [])
    return name(s) + (f" ({', '.join(more)})" if more else "")


def label(r: dict) -> str:
    """What a drive is called in a list."""
    model = model_name(r["state"])
    return title(r) if away(r["state"]) else r["disk"] + (f" \u00b7 {model}" if model else "")


def how_many(rows: list[dict]) -> str:
    """"10 drives and 2 pools"."""
    pools = sum(bool(r["state"].get("virtual")) for r in rows)
    n = len(rows) - pools
    return " and ".join(f"{k} {word}{'' if k == 1 else 's'}" for k, word in ((n, "drive"), (pools, "pool")) if k)


def row(s: dict, at: float, t: float) -> dict:
    """A saved disk as the rest of FrameMedic uses it (at: when it was checked, t: now). disk, model, serial, status
    and detail read as earlier versions wrote them, so going back to one keeps its warnings and its pause."""
    by_smart = any(f["level"] == FAILING and k.startswith("smartctl:") for k, f in s["findings"].items())
    if not by_smart and level(s) != FAILING:
        by_smart = s.get("smart_at") == at
    facts = [size_words(s.get("size")), f"{s['temp']} C" if s.get("temp") else "",
             f"{s['hours']:,} h on" if s.get("hours") else ""]
    seen_it = _seen_before(s, at)
    detail = what_found(s, at) or (f"nothing new; you've seen: {seen_it}" if seen_it else
                                   NOT_SAID if kind(s, t) == "unknown" else "no problems reported")
    if s.get("forgotten"):
        detail = "forgotten: it doesn't count while it's gone"
    elif s.get("missing"):
        detail = f"not connected since {_day(s['missing'])}; {detail}"
    source = ", ".join(x for x in facts if x) + "; " if any(facts) else ""
    return {"at": at, "disk": name(s), "model": s["model"], "serial": s["serial"], "status": status(s, t),
            "detail": f"{detail} [{source}{'smartctl' if by_smart else 'Windows'}]", "kind": kind(s, t), "state": s}


def order(r: dict) -> tuple:
    """The worst first, then by number; pools last."""
    s = r["state"]
    worst = 0 if r["status"] == "failing" else {"warning": 1, "missing": 2, "unknown": 2}.get(r["kind"], 3)
    return worst, bool(s.get("virtual")), s["number"] if s.get("number") is not None else 9999, s.get("name") or ""


def why_paused(rows: list[dict]) -> str:
    """For the drives that pause replacements: which, and what ends it; "" when none does. Without their models or
    serials: this goes to the activity log, which can be exported."""
    out = []
    for r in rows:
        if r.get("status") == "failing":
            s = r.get("state") or {}
            out.append(f"a failing drive isn't connected any more (it was {name({**s, 'missing': None})}); if it's gone "
                       "for good, choose Forget this disk on the Drives page"
                       if s.get("missing") else f"{r.get('disk')} {how_bad(r)} (see Drives)")
    return "; ".join(dict.fromkeys(out))


# ---------------------------------------------------------------------------- rows from other versions

_KEPT = re.compile(r"SMART reported this disk failing at its last check.*?\): ", re.S)
_ALSO, _UNSEEN = "Windows also reports this disk failing; ", "This disk wasn't found in this check. "
_MERGED = "Windows reports this disk failing; SMART: "
# what said nothing lasting about a drive
_MOMENT = re.compile(r"running hot \(.*\)|detailed counters need administrator rights|not connected since \S+|"
                     r"no problems reported")
_CABLE = re.compile(r"(\d{1,15}) interface CRC errors \(often a cable\)")
_COUNTED = re.compile(r"(\d{1,15}) uncorrected read errors")           # (Windows' counters: for administrators only)


def from_row(r: dict) -> dict:
    """A row saved without a state (by an earlier version, or a state that can't be read) as one: a failing or warning
    row becomes one finding with the row's own words, from the source the row names."""
    s = blank()
    detail = words_of(r.get("detail"))
    m = re.search(r"\s*\[([^\[\]]*)\]$", detail)
    facts = m.group(1) if m else ""
    by_smart = facts.strip().endswith("smartctl")
    said = detail[:m.start()] if m else detail
    at = (number(r.get("at")) if _moment(r.get("at")) else None) or 0.0
    if said.startswith(_UNSEEN):
        s["unseen"], said = at, said.removeprefix(_UNSEEN)
    also = said.startswith(_ALSO)
    said, kept = _KEPT.subn("", said.removeprefix(_ALSO))
    disk, bad = words_of(r.get("disk")).removesuffix(" (not connected)"), r.get("status")
    m = re.match(r"Disk (\d{1,4})\b", disk)
    s.update(old=True, name=disk, by="windows" if m else "smartctl", model=words_of(r.get("model")),
             number=int(m.group(1)) if m else device_number(disk), serial=words_of(r.get("serial")))
    s["virtual"] = bool(VIRTUAL_MODEL.search(s["model"]))
    s["win"] = {"uid": "", "sn": norm(s["serial"])}
    if by_smart and not kept and bad in ("healthy", WARNING, FAILING):
        s["smart_at"] = at
    age = re.search(r"([\d,]{1,9}) h on\b", facts)
    if by_smart and age:                                    # (so an answer of zeros is known for one)
        s["hours_max"] = number(int(age.group(1).replace(",", "") or 0))
    if bad == FAILING and (also or said.startswith(_MERGED)):       # (Windows' finding, in a row marked as SMART's)
        s["findings"]["windows:legacy"] = {"level": FAILING, "text": "Windows reports this disk failing", "at": at}
        if said.startswith(_MERGED):                        # (SMART itself found nothing that bad)
            bad, said = WARNING, said.removeprefix(_MERGED)
    parts = [p for p in said.split("; ") if p and not _MOMENT.fullmatch(p)]
    cable = next(filter(None, map(_CABLE.fullmatch, parts)), None)
    if cable and by_smart:                                  # (only a note now, unless it has risen since)
        s["findings"]["smartctl:crc"] = {"level": NOTE, "n": int(cable.group(1)), "at": at}
        parts.remove(cable.group(0))
    counted = next(filter(None, map(_COUNTED.fullmatch, parts)), None)
    if counted and not by_smart:
        s["findings"]["windows:errors"] = {"level": WARNING, "n": int(counted.group(1)), "at": at}
        parts.remove(counted.group(0))
    said = "; ".join(parts) or (said or "found by an earlier version" if bad == FAILING else "")
    if bad in (FAILING, WARNING) and said:
        s["findings"]["smartctl:legacy" if by_smart else "windows:legacy"] = {
            "level": bad, "text": said, "at": at, **({"undated": True} if kept else {})}
    s["health"] = 0 if bad == "healthy" or bad == WARNING and not said else None       # (only hot: well otherwise)
    return s

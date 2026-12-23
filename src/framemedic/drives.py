"""What drives report, judged, and what's remembered about each drive from one check to the next.

Nothing here reads a disk or the database (smart.py does both), so every rule can be tried on its own.

A finding is one thing one source said about one drive ("500 reallocated sectors", from SMART). It goes away only when
the same source really reads that value again from the same drive. A check that couldn't (no administrator rights, no
answer in time, a damaged or made-up answer, the drive unplugged) carries it on as it was.

A failing finding pauses automatic replacements and deletions; a warning is shown; a note is only in the drive's
details."""
from __future__ import annotations

import copy
import math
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
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0:
        return None
    return x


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
    """findings: {code: finding}. checked: the codes whose value was really read, so a finding that's gone is gone."""
    r = {"source": source, "outcome": "read", "name": "", "number": None, "ids": {}, "model": "", "serial": "",
         "size": None, "ssd": None, "findings": {}, "checked": set(), "temp": None, "hours": None, "used": None,
         "answered": False, "full": False, **kw}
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


def judge_smart(name: str, j: dict) -> dict:
    """smartctl's answer (-a --json=o) for one device."""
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
    f = SimpleNamespace(
        nv=nv, attrs=attrs, hours=hours, scsi=protocol == "SCSI", ssd=bool(nv) or protocol == "NVME" or rotation == 0,
        # smartctl's own guess from the attributes, when the drive's verdict didn't come through
        guess="based on an attribute check" in said.lower(),
        # smartctl reports a damaged attribute table in its text only, and shows its numbers all the same
        whole=not any(isinstance(ln, str) and re.search(r"Attribute (Data|Thresholds) Structure error: invalid SMART "
                                                        r"checksum", ln) for ln in printed))
    r = _judge(_reading("smartctl", name=name, number=device_number(name), ids=_own_ids(j),
                        model=words_of(j.get("model_name")) or words_of(j.get("scsi_model_name"))
                        or words_of(j.get("model_family")), serial=words_of(j.get("serial_number")),
                        size=number(as_dict(j.get("user_capacity")).get("bytes")),
                        ssd=f.ssd or (False if rotation else None), hours=hours, used=number(nv.get("percentage_used"))),
               (_verdict, _critical, _counts, _cable, _self_test, _below_limit, _worn, _hot), j, f)
    temp = number(as_dict(j.get("temperature")).get("current"))
    r["temp"] = temp if temp and temp < 150 else None
    r["answered"] = isinstance(passed, bool) or number(nv.get("critical_warning")) is not None
    r["full"] = bool(r["checked"] & {"verdict", "critical"}) and (bool(nv) or f.scsi or bool(attrs) and f.whole)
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
    if passed is False:
        if not number(f.nv.get("critical_warning")):        # (NVMe: its critical warning says why)
            yield "verdict", True, {"level": FAILING}
    elif passed is True:
        yield "verdict", not f.guess, None


def _critical(j, f):
    bits = number(f.nv.get("critical_warning"))
    if bits is not None:
        yield "critical", True, {"level": FAILING, "n": bits} if bits else None


def _attr(f, i: int, word: str):
    """(is it there, its count) of a SMART attribute, by number and by smartctl's name for it: some drives use the
    number for something else."""
    for a in f.attrs:
        name = words_of(a.get("name")).lower()
        if number(a.get("id")) == i and (not word or not name or word in name):
            raw = as_dict(a.get("raw"))
            # some drives pack several numbers into one value; smartctl's text starts with the count
            m = re.match(r"\s*(\d{1,18})(?=\s|$)", raw["string"]) if isinstance(raw.get("string"), str) else None
            return True, int(m.group(1)) if m else number(raw.get("value"))
    return False, None


def _counts(j, f):
    for i, word, code in ((5, "", "realloc"), (197, "pending", "pending"), (198, "uncor", "offline"),
                          (187, "uncor", "uncorrect"), (184, "end-to-end", "endtoend")):
        n = _attr(f, i, word)[1]
        if n is not None:
            many = n > 100 and (code == "realloc" or code in ("pending", "offline") and not f.ssd)
            yield code, f.whole, {"level": FAILING if many else WARNING, "n": n} if n else None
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
                yield "selftest", True, None
            break
        if passed is False:
            failed.append(at)
    if not failed:
        return
    # one from long ago only warns, when everything needed to say so was read
    age = None
    if f.hours is not None and failed[0] is not None:
        age = f.hours - failed[0] if f.nv else (f.hours - failed[0]) % 65536      # (a hard disk's log starts again)
    waiting = any(_attr(f, i, w)[1] for i, w in ((197, "pending"), (198, "uncor")))
    old = age is not None and age > 1000 and not waiting and (bool(f.nv) or bool(f.attrs) and f.whole)
    yield "selftest", True, {"level": WARNING if old else FAILING, "n": len(failed), "hours": failed[0]}


def _below_limit(j, f):
    for a in f.attrs:
        i, limit = number(a.get("id")), number(a.get("thresh"))
        # 0 and 255 are no real limits; 190 and 194 are temperatures
        if i is None or i in (190, 194) or limit is None or not 1 <= limit <= 253:
            continue
        low = a.get("when_failed") == "now"
        level = FAILING if as_dict(a.get("flags")).get("prefailure") is True else WARNING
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


def judge_windows(d: dict) -> dict:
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
                 serial=words_of(d.get("serial")), size=number(d.get("size")) or None,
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
    elif f.health == 1 or lost:
        yield "health", f.health is not None, {"level": WARNING, **({"why": lost} if lost else {})}
    elif f.health == 0:
        yield "health", True, None
    broken = next((_BROKEN[o] for o in f.ops if o in _BROKEN), None)
    known = bool(f.ops) and all(o in _OTHER or o in _LOST or o in _BROKEN for o in f.ops)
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
    """Several readings of one drive as one: the worst of what each found."""
    one = {**readings[0], "findings": dict(readings[0]["findings"]), "checked": set(readings[0]["checked"])}
    for r in readings[1:]:
        one["checked"] |= r["checked"]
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
        near = [d for d in disks if d["win"] and not d["smart"] and ids & set(d["win"]["win"].values())
                and not _far(d["win"]["size"], s["size"])]
        again = [d for d in disks if any(o["ids"].get("sn") and o["ids"] == s["ids"] for o in d["smart"])]
        if len(near) == 1:
            near[0]["smart"].append(s)
        elif len(again) == 1:                               # the same drive by another path
            again[0]["smart"].append(s)
        elif s["findings"] or s["checked"] or s["ids"]:
            disks.append({"win": None, "smart": [s]})
    for d in disks:
        read = [s for s in d["smart"] if s["outcome"] == "read"]
        d["one"] = _together(read or d["smart"][:1]) if d["smart"] else None
    return disks


def _how_sure(d: dict, s: dict) -> int:
    """How surely a disk of this check (d) is a saved one (s): 4 by what the drive itself says it is, 3 by a worldwide
    id, 2 by a serial, 1 when neither has any id and they look the same; 0 not, or nothing says so."""
    w, one = d["win"], d["one"] or {}
    own, was = one.get("ids") or {}, s["ids"]
    both = [k for k in ("sn", "wwn", "eui") if own.get(k) and was.get(k)]
    if any(own[k] != was[k] for k in both):
        return 0                                            # whatever else they share: a dock shows its own
    if both:
        return 4
    size = one.get("size") or (w or {}).get("size")
    if _far(size, s.get("size")):
        return 0
    shown, showed = (w or {}).get("win") or {}, s["win"]
    serials = {own.get("sn"), shown.get("sn")} - {None, ""}
    before = {was.get("sn"), showed.get("sn")} - {None, ""}
    if shown.get("sn") and showed.get("sn") and not serials & before:
        return 0
    world = {own.get("wwn"), own.get("eui"), shown.get("uid")} - {None, ""}
    then = {was.get("wwn"), was.get("eui"), showed.get("uid")} - {None, ""}
    if world & then:
        return 3
    if serials & before:
        return 2
    if (world or serials) and (then or before):
        return 0
    names = {norm(one.get("model")), norm((w or {}).get("model"))} - {""}
    return 1 if names & {norm(s["model"]), norm(s.get("win_model"))} else 0


def _place(x: dict):
    """Windows' number for a disk, or smartctl's name for one that has none."""
    return x["number"] if x.get("number") is not None else x.get("name") or None


def _match(disks: list[dict], saved: list[dict]) -> dict[int, int]:
    """Which saved disk each disk is, one to one, the surest first. Between several that look the same, the one in
    the same place; when that doesn't settle it either, none (the saved one then keeps a row of its own)."""
    here = [_place(d["win"] or d["one"]) for d in disks]
    sure = {(i, j): _how_sure(d, s) for i, d in enumerate(disks) for j, s in enumerate(saved)}
    pairs: dict[int, int] = {}
    for level in (4, 3, 2, 1):
        edges = {e for e, n in sure.items() if n == level}
        while True:
            edges = {(i, j) for i, j in edges if i not in pairs and j not in pairs.values()}
            alone = [e for e in edges if not any((e[0] == o[0]) != (e[1] == o[1]) for o in edges)]
            same = [e for e in edges if here[e[0]] is not None and here[e[0]] == _place(saved[e[1]])]
            same = [e for e in same if not any((e[0] == o[0]) != (e[1] == o[1]) for o in same)]
            pick = next(iter(sorted(alone) or sorted(same)), None)
            if pick is None:
                break
            pairs[pick[0]] = pick[1]
    return pairs


# ---------------------------------------------------------------------------- from one check to the next

def blank() -> dict:
    return {"v": VERSION, "ids": {}, "win": {}, "by": "", "number": None, "name": "", "model": "", "serial": "",
            "size": None, "findings": {}, "seen": {}}


def valid(s) -> bool:
    """Can a saved state be used? (One that can't is read like a row from before there were any.)"""
    return (isinstance(s, dict) and s.get("v") == VERSION
            and all(isinstance(s.get(k), dict) for k in ("ids", "win", "findings", "seen"))
            and all(":" in k and isinstance(f, dict) and f.get("level") in RANK and number(f.get("at")) is not None
                    and all(f.get(x) is None or number(f[x]) is not None for x in ("n", "rose", "unread"))
                    for k, f in s["findings"].items())
            and all(isinstance(v, str) for k in ("ids", "win") for v in s[k].values())
            and all(number(v) is not None for v in s["seen"].values())
            and all(isinstance(s.get(k), str) for k in ("by", "name", "model", "serial"))
            and isinstance(s.get("letters", []), list)
            and all(s.get(k) is None or number(s[k]) is not None for k in
                    ("number", "size", "hours", "hours_max", "hours_low", "smart_at", "tried", "missing", "forgotten",
                     "temp")))


def merge(saved: list[dict], win: list[dict] | None, smart: list[dict], t: float, admin: bool = False,
          listed: bool = False) -> list[dict]:
    """The drives after a check, from how they were saved and what was read. win: None when Windows' list couldn't be
    read; listed: whether smartctl's could; admin: with administrator rights."""
    disks = _join(win or [], smart)
    mine = [s for s in saved if not s.get("old")]
    old = [s for s in saved if s.get("old")]
    pairs = _match(disks, mine)
    before = [copy.deepcopy(mine[pairs[i]]) if i in pairs else blank() for i in range(len(disks))]
    alone = [s for j, s in enumerate(mine) if j not in pairs.values()]
    for s in old:                                           # rows from another version: several can be one disk
        sure = [_how_sure(d, s) for d in disks]
        best = [i for i, n in enumerate(sure) if n and n == max(sure)]
        if len(best) > 1:
            best = [i for i in best if _place(disks[i]["win"] or disks[i]["one"]) == _place(s)]
        if len(best) == 1:
            _add_old(before[best[0]], s)
        else:
            alone.append(s)
    out = [_here(s, d, t, admin, listed) for s, d in zip(before, disks)]
    silent = {n for s in smart if s["outcome"] != "read" for n in (s["name"], f"Disk {s['number']}")}
    out += [s for s in (_not_here(s, t, win is not None, admin and listed and s["name"] not in silent)
                        for s in alone) if s]
    return out


def _add_old(s: dict, old: dict) -> None:
    for key, f in old["findings"].items():
        source = key.split(":")[0]
        if any(k.split(":")[0] == source and g["level"] == FAILING for k, g in s["findings"].items()):
            continue                                        # (already known, with more to say about it)
        if key not in s["findings"] or RANK[f["level"]] > RANK[s["findings"][key]["level"]]:
            s["findings"][key] = dict(f)
    if old.get("smart_at") and not s.get("smart_at"):
        s["smart_at"] = old["smart_at"]


def _here(s: dict, d: dict, t: float, admin: bool, listed: bool) -> dict:
    """A saved disk (or a new one) that this check saw."""
    w, one = d["win"], d["one"]
    for k in ("missing", "forgotten"):
        s.pop(k, None)
    s["findings"] = {k: f for k, f in s["findings"].items() if not k.endswith(":hot")}      # (only ever this moment's)
    s["temp"] = None
    read = bool(one) and one["outcome"] == "read"
    smart = read and one["answered"]
    if w:
        s.update(by="windows", number=w["number"], name=w["name"], win=w["win"], health=w["health"], bus=w["bus"],
                 letters=w["letters"], virtual=w["virtual"], ssd=w["ssd"], temp=w["temp"], win_model=w["model"])
        for k in ("model", "serial", "size"):
            if w[k] and not (s["ids"] and s[k]):            # (what the drive itself said stays)
                s[k] = w[k]
        _apply(s, "windows", w, t, lambda code: code not in COUNTERS or admin, skip=COUNTERS if smart else ())
    else:
        s["by"] = s["by"] or "smartctl"
        s["number"] = one["number"]
        s["name"] = f"Disk {one['number']}" if one["number"] is not None else one["name"]
        s["health"] = None                                  # (Windows wasn't asked)
    if read:
        s["ids"] = {**s["ids"], **one["ids"]}
        s.update({k: one[k] for k in ("model", "serial", "size") if one[k]})
        if one["ssd"] is not None:
            s["ssd"] = one["ssd"]
        # Power-on hours never go back: an answer that says so (all zeros, say) clears nothing, unless the counter
        # really started again, which shows when it moves on from there
        h, low = one["hours"], s.pop("hours_low", None)
        sound = h is None or h >= (s.get("hours_max") or 0) - 24 or bool(low) and h > low
        _apply(s, "smartctl", one, t, lambda code: admin, sound=sound)
        if sound:
            if smart:
                s["smart_at"] = t
                for code in COUNTERS:
                    s["findings"].pop(f"windows:{code}", None)
                    s["seen"].pop(f"windows:{code}", None)
            s.update({k: one[k] for k in ("temp", "hours", "used") if one[k] is not None})
            if h is not None:
                s["hours_max"] = max(s.get("hours_max") or 0, h) if not low else h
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
    for code, f in r["findings"].items():
        if code in skip:
            continue
        key = f"{source}:{code}"
        was = s["findings"].get(key)
        new = {**f, "at": t}
        if code == "crc":
            _rising(new, was, t)
        if was and not sound and RANK[new["level"]] < RANK[was["level"]]:
            continue
        s["findings"][key] = new
    if sound:
        gone = {f"{source}:{c}" for c in r["checked"] - set(r["findings"]) if c not in skip}
        if r["full"] or source == "windows" and "health" in r["checked"]:
            gone.add(f"{source}:legacy")
        for key in gone:
            s["findings"].pop(key, None)
            s["seen"].pop(key, None)
    for key, f in s["findings"].items():
        src, code = key.split(":", 1)
        if src == source and f["at"] != t and asked(code):
            f.setdefault("unread", t)


def _rising(new: dict, was: dict | None, t: float) -> None:
    """Cable errors stay counted for good, so the count means nothing until it rises: then a warning for a month."""
    rose = (was or {}).get("rose")
    if was and new["n"] > (was.get("n") or 0):
        rose = t
    if rose is not None and abs(t - rose) < FRESH:
        new.update(level=WARNING, rose=rose)


def _not_here(s: dict, t: float, windows_listed: bool, smart_listed: bool) -> dict | None:
    """A saved disk this check didn't see: what's kept of it, or None. It's only gone when whatever listed it before
    could be asked again and doesn't list it."""
    s = copy.deepcopy(s)
    s["findings"] = {k: f for k, f in s["findings"].items() if not k.endswith(":hot")}
    s.update(temp=None, health=None)
    levels = {f["level"] for f in s["findings"].values()}
    if s.get("forgotten"):
        return s if FAILING in levels else None
    if not s.get("missing"):
        if not (windows_listed if s["by"] == "windows" else smart_listed):
            return s
        s["missing"] = t
        s["letters"] = []
    if FAILING in levels:
        return s
    return s if WARNING in levels and abs(t - s["missing"]) < FRESH else None


# ---------------------------------------------------------------------------- what the user can do

def _lost(s: dict) -> list[str]:
    """The failing findings that can't be read any more, even with administrator rights."""
    return [k for k, f in s["findings"].items() if f["level"] == FAILING and f.get("unread")]


def can_forget(s: dict | None) -> bool:
    """A disk that's gone, or a failing finding that can't be read any more."""
    return bool(s) and not s.get("forgotten") and bool(s.get("missing") or _lost(s))


def to_forget(r: dict) -> str:
    """What would stop counting, in words ("" when only a disk that's gone would leave the list)."""
    s = r["state"]
    keys = [k for k, f in s["findings"].items() if f["level"] != NOTE] if s.get("missing") else _lost(s)
    return "; ".join(_dated(k, s["findings"][k], r["at"]) for k in keys)


def forget(s: dict, t: float) -> None:
    """A disk that's gone stops counting (what's known of it counts again if it comes back); on one that's there,
    the failing findings nothing can read any more go."""
    if s.get("missing"):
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
    if s.get("health") == 0:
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
        return _TEXT[code][n != 1].format(n=n)
    if code == "crc" and n is not None:
        return f"{n:,} cable (interface CRC) error{'' if n == 1 else 's'}" + ("" if f["level"] == NOTE else ", rising")
    if code == "verdict":
        return "SMART says it's failing (its own health check failed)"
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
    return f"{f.get('name') or code} is below the maker's limit"


REPLACE = "Copy what's on it to another drive, then replace it."


def advice(key: str, f: dict) -> str:
    """What to do about a finding."""
    code, n, bad = key.split(":", 1)[1], f.get("n"), f["level"] == FAILING
    if code == "critical" and n == 2:
        return ("It's far too hot, or its sensor is wrong. Improve its cooling: this ends when the drive says it's back "
                "to normal.")
    if code == "selftest":
        return ("A full (extended) self-test that passes ends this. " + (
            "Until then, copy what's on it to another drive." if bad else "It failed long ago: keep a backup."))
    if bad:
        return REPLACE
    if code == "crc" and f["level"] == WARNING:
        return "Errors between the drive and the PC are going up. Reseat or replace its cable."
    if code == "crc":
        return "Usually the cable or its plug, not the drive. The count never goes down: it only matters if it rises."
    if code in ("realloc", "grown"):
        return "It replaced bad spots with spare ones. Fine while the number stays the same; keep a backup."
    if code in ("pending", "offline"):
        return "It can't read these spots now, so files on them may be damaged. Keep a backup and watch the number."
    if code in ("worn", "wear"):
        return "Little of its rated life is left. Plan to replace it, and keep a backup."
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
_ORDER = ("verdict", "critical", "health", "hardware", "selftest", "pending", "offline", "uncorrect", "endtoend",
          "media", "unfixed", "grown", "realloc", "errors", "", "legacy", "worn", "wear", "hot", "crc")


def _serious(key: str) -> tuple:
    code = key.split(":", 1)[1]
    return _ORDER.index(code if code in _ORDER else ""), key


def _counting(s: dict) -> list[str]:
    """The findings that count for a disk, the worst first."""
    return sorted((k for k, f in s["findings"].items() if f["level"] == FAILING), key=_serious) + sorted(
        warnings(s), key=_serious)


def what_found(s: dict, at: float) -> str:
    """What's wrong with a disk; "" for nothing."""
    return "; ".join(_dated(k, s["findings"][k], at) for k in _counting(s))


def findings(r: dict) -> list[tuple[str, str, str]]:
    """Everything known about a drive as (what, what to do, level), the worst first: also what doesn't count, which
    is a note or a warning the user has seen."""
    s, out = r["state"], []
    first = _counting(s)
    rest = sorted((k for k in s["findings"] if k not in first),
                  key=lambda k: (-RANK[s["findings"][k]["level"]], _serious(k)))
    for k in first + rest:
        f = s["findings"][k]
        seen_it = " (you've seen this)" if k in rest and f["level"] == WARNING else ""
        out.append((_dated(k, f, r["at"]) + seen_it, "" if s.get("missing") else advice(k, f),
                    NOTE if k in rest else f["level"]))
    return out


def warning_advice(r: dict) -> str:
    """What to do about a drive that needs watching, for a short notice."""
    keys = _counting(r["state"]) if r.get("state") else []
    if len(keys) == 1:
        return advice(keys[0], r["state"]["findings"][keys[0]])
    return "Drives says what to do about each." if keys else "Back up what's on it."


def summary(r: dict) -> str:
    """What was found on a drive, in one line, or how much was checked."""
    found = what_found(r["state"], r["at"])
    return found[:1].upper() + found[1:] if found else {
        "ok": "No problems", "basic": "No problems in Windows' basic check", "missing": "You've seen this warning"}.get(
            r["kind"], "Windows doesn't say how it is")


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
    return bool(s) and not s.get("virtual") and not s.get("missing") and abs(r["at"] - read) > FRESH and tried <= read


def _failing(r: dict) -> list[tuple[str, dict]]:
    found = (r.get("state") or {}).get("findings") or {}
    return [(k, f) for k, f in found.items() if f["level"] == FAILING] if r["status"] == FAILING else []


def what_clears_it(r: dict, smartctl: bool = True) -> str:
    """How a failing drive stops counting when the next check alone can't do that; "" otherwise. smartctl: is it there
    to use?"""
    bad = _failing(r)
    if not bad:
        return ""
    if r["state"].get("missing"):
        return "If it's gone for good, choose Forget this disk."
    if all(f.get("unread") for _k, f in bad):
        return "This can't be read again: if you know the drive is fine, choose Forget this finding."
    if any(k.startswith("smartctl:") and f["at"] != r["at"] for k, f in bad):
        return "Only a new SMART reading can clear this: " + (
            "" if smartctl else "choose smartctl.exe in Settings > App > Tools, then ") + (
            "run FrameMedic as administrator and choose Check now.")
    return ""


def what_ends_it(r: dict, smartctl: bool = True) -> str:
    """What to do about a failing drive, which ends the pause it causes; "" for one that isn't failing."""
    do = [] if (r.get("state") or {}).get("missing") else [advice(k, f) for k, f in _failing(r)]
    return " ".join(x for x in (REPLACE if REPLACE in do else do[0] if do else "", what_clears_it(r, smartctl)) if x)


def name(s: dict) -> str:
    n = f"Disk {s['number']}" if s.get("number") is not None else s.get("name") or "Disk"
    return n + (" (not connected)" if s.get("missing") else "")


def model_name(s: dict) -> str:
    """A drive's model without what Windows puts around it."""
    return re.sub(r"^ATA\s+|[\s_]+$", "", s.get("model") or "")


def title(r: dict) -> str:
    """What a drive is called in a sentence: its number, letters and model, or for one that's gone its model and the
    end of its serial. For the window only: the log leaves models and serials out."""
    s = r.get("state")
    if not s:
        return f"Drive {r.get('model') or r.get('disk')}"
    model = model_name(s)
    if s.get("missing"):
        serial = re.sub(r"[^0-9A-Za-z]", "", s["serial"])[-4:]
        return (model or name({**s, "missing": None})) + (f" (serial ending {serial})" if serial else "")
    more = [f"{c}:" for c in s.get("letters") or [] if isinstance(c, str)] + ([model] if model else [])
    return name(s) + (f" ({', '.join(more)})" if more else "")


def label(r: dict) -> str:
    """What a drive is called in a list."""
    model = model_name(r["state"])
    return title(r) if r["state"].get("missing") else r["disk"] + (f" \u00b7 {model}" if model else "")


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
    detail = what_found(s, at) or "no problems reported"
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
                       if s.get("missing") else f"{r.get('disk')} is failing (see Drives)")
    return "; ".join(dict.fromkeys(out))


# ---------------------------------------------------------------------------- rows from other versions

_KEPT = re.compile(r"SMART reported this disk failing at its last check.*?\): ", re.S)
_ALSO, _UNSEEN = "Windows also reports this disk failing; ", "This disk wasn't found in this check. "
_MERGED = "Windows reports this disk failing; SMART: "
# what said nothing lasting about a drive
_MOMENT = re.compile(r"running hot \(.*\)|detailed counters need administrator rights|not connected since \S+|"
                     r"no problems reported")
_CABLE = re.compile(r"(\d{1,15}) interface CRC errors \(often a cable\)")


def from_row(r: dict) -> dict:
    """A row saved without a state (by an earlier version, or a state that can't be read) as one: a failing or warning
    row becomes one finding with the row's own words, from the source the row names."""
    s = blank()
    detail = words_of(r.get("detail"))
    m = re.search(r"\s*\[([^\[\]]*)\]$", detail)
    by_smart = bool(m) and m.group(1).strip().endswith("smartctl")
    said = detail[:m.start()] if m else detail
    said = said.removeprefix(_UNSEEN)
    also = said.startswith(_ALSO)
    said, kept = _KEPT.subn("", said.removeprefix(_ALSO))
    at = number(r.get("at")) or 0.0
    disk, bad = words_of(r.get("disk")), r.get("status")
    m = re.match(r"Disk (\d{1,4})\b", disk)
    s.update(old=True, name=disk, by="windows" if m else "smartctl", model=words_of(r.get("model")),
             number=int(m.group(1)) if m else device_number(disk), serial=words_of(r.get("serial")),
             health=0 if bad == "healthy" else None)
    s["win"] = {"uid": "", "sn": norm(s["serial"])}
    if by_smart and not kept and bad in ("healthy", WARNING, FAILING):
        s["smart_at"] = at
    if bad == FAILING and (also or said.startswith(_MERGED)):       # (Windows' finding, in a row marked as SMART's)
        s["findings"]["windows:legacy"] = {"level": FAILING, "text": "Windows reports this disk failing", "at": at}
        if not also:
            bad, said = WARNING, said.removeprefix(_MERGED)
    parts = [p for p in said.split("; ") if p and not _MOMENT.fullmatch(p)]
    cable = next(filter(None, map(_CABLE.fullmatch, parts)), None)
    if cable and by_smart:                                  # (only a note now, unless it has risen since)
        s["findings"]["smartctl:crc"] = {"level": NOTE, "n": int(cable.group(1)), "at": at}
        parts.remove(cable.group(0))
    said = "; ".join(parts) or (said if bad == FAILING else "")
    if bad in (FAILING, WARNING) and said:
        s["findings"]["smartctl:legacy" if by_smart else "windows:legacy"] = {
            "level": bad, "text": said, "at": at, **({"undated": True} if kept else {})}
    return s

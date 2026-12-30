"""Report data, CSV export and a self-contained HTML report (charts are inline SVG, drawn here).
PDF export lives in the GUI package because it uses Qt's PDF writer."""
from __future__ import annotations

import csv
import datetime as dt
import html
import json
import os
import time
import re
import sqlite3

from . import APP_NAME, __version__, drives, paths, smart, store
from .util import compact, fmt_ts, human_size, now

# Status colours (reserved for state; always shown with a label too) and two categorical slots.
STATUS = {"ok": "#0aac23", "suspect": "#fbb315", "corrupt": "#dc3c3d",
          "pending": "#9c9c9c", "ignored": "#c9c9c9", "unchecked": "#e3e3e3"}
STATUS_DARK = {"ok": "#0aac23", "suspect": "#fbb315", "corrupt": "#dc3c3d",
               "pending": "#6f6f6f", "ignored": "#4a4a4a", "unchecked": "#333333"}
SERIES = ["#257de0", "#f47230"]
SERIES_DARK = ["#338ced", "#e76624"]
VERDICT_ORDER = ["ok", "pending", "suspect", "corrupt", "ignored", "unchecked"]
VERDICT_LABEL = {"ok": "OK", "pending": "Quick-checked", "suspect": "Suspect", "corrupt": "Corrupt",
                 "ignored": "Ignored", "unchecked": "Not checked yet"}


BITROT_SQL = ("SELECT COUNT(*) FROM files WHERE hash_detail LIKE '%bitrot%' "
              "AND hash_status IN ('suspect','corrupt')")
_risky_cache: dict = {}


def _risky_next(con) -> int:
    """Files still waiting for a deep check that show clear warning signs; they're checked first. (Being in
    the same show as a corrupt file only nudges the order, so it isn't counted here.) Cached for a minute:
    the dashboard refreshes often during a run."""
    from .engine import RISK_STRONG, risk_scores
    keys = [r[0] for r in con.execute("SELECT pkey FROM files WHERE probe_status IN ('ok','suspect') "
                                      "AND deep_status IS NULL")]
    if not keys:
        return 0
    db = next((r[2] for r in con.execute("PRAGMA database_list") if r[1] == "main"), "")
    ck, now_t = (db, len(keys)), time.monotonic()
    hit = _risky_cache.get(ck)
    if hit and now_t - hit[0] < 60:
        return hit[1]
    n = sum(1 for _sc, why in risk_scores(con, keys).values() if RISK_STRONG & set(why))
    _risky_cache.clear()
    _risky_cache[ck] = (now_t, n)
    return n


# replacements Sonarr/Radarr couldn't confirm since a given time (only this database's own, in a status the reason
# belongs to)
WAIT_STATUSES = ("pending", "replaced", "superseded", "verified", "needs_attention")
CONFIRM_STUCK_SQL = ("SELECT COUNT(*) FROM actions WHERE wait_kind='confirm' AND wait_since < ? AND imported IS NULL "
                     "AND status IN ('replaced','verified','needs_attention') AND delete_requested IS NULL")


def corrupt_note(s: dict) -> str:
    """Under the Corrupt count: how many can be replaced, when some are in folders without Sonarr/Radarr, or you
    restored them from quarantine."""
    n, u, r = s["counts"].get("corrupt", 0), s.get("corrupt_unlinked", 0), s.get("corrupt_restored", 0)
    if n and s.get("corrupt_unknown"):
        return "checking which can be replaced"
    if not u and not r:
        return "eligible for replacement"
    parts = [(n - u - r, "can be replaced"), (u, "reported only"), (r, "restored by you")]
    parts = [(k, text) for k, text in parts if k > 0]
    return parts[0][1] if len(parts) == 1 else ", ".join(f"{k:,} {text}" for k, text in parts)


def summary(con, ctx=None, resolve: bool = True) -> dict:
    """resolve False (the window): who replaces what comes only from the copy worked out in the background
    (settings.folder_status), never from the disk; anything not known yet is shown as being checked."""
    tot = con.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files").fetchone()
    counts = {k: 0 for k in VERDICT_ORDER}
    for v, n in con.execute("SELECT COALESCE(verdict,'unchecked'), COUNT(*) FROM files GROUP BY 1"):
        counts[v] = n
    probed = con.execute("SELECT COUNT(*) FROM files WHERE probe_status IS NOT NULL").fetchone()[0]
    deep = con.execute("SELECT COUNT(*) FROM files WHERE deep_status IS NOT NULL").fetchone()[0]
    fs = None
    if ctx is not None:
        from . import settings as settings_mod
        usable = None if os.environ.get("FRAMEMEDIC_DEMO") == "1" else set(getattr(ctx, "arrs", {}) or {})
        if resolve:                                                  # (screenshots: invented connections count)
            flagged = [p for (p,) in con.execute("SELECT path FROM files WHERE verdict IN ('corrupt','suspect')")]
            fs = settings_mod.folder_status(ctx.settings, usable, flagged)
        else:
            fs = settings_mod.cached_folder_status(ctx.settings, usable)

    def st(root):
        if fs is None:
            return ("", "unknown") if ctx is not None else ("", "")
        return fs["roots"].get(os.path.normcase(os.path.normpath(root or "")), ("", "none")) if root else ("", "none")
    libs: dict[str, dict] = {}
    for root, v, n in con.execute("SELECT root, COALESCE(verdict,'unchecked'), COUNT(*) FROM files GROUP BY 1,2"):
        libs.setdefault(root, {k: 0 for k in VERDICT_ORDER})[v] = n
    libraries = [{"root": r, "service": st(r)[0] if st(r)[1] == "arr" else
                  ({"scan": "scan only: reported, not replaced", "none": "no Sonarr/Radarr: reported, not replaced",
                    "nokey": f"{st(r)[0]}: reported until it can be reached",
                    "overlap": "overlapping folders: reported, not replaced",
                    "held": "holds the quarantine folder: reported, not replaced"}.get(st(r)[1], "")),
                  "kind": st(r)[1], "counts": c, "total": sum(c.values())}
                 for r, c in sorted(libs.items(), key=lambda x: x[0] or "")]
    # broken files no Sonarr/Radarr will be asked to replace: each one by the rules used when acting
    # (and those you restored from quarantine, which are left alone until you mark them)
    corrupt_unlinked = corrupt_unknown = corrupt_restored = 0
    from .util import key_of
    try:
        broken = con.execute(f"SELECT path, {store.RESTORED_SQL} FROM files WHERE verdict='corrupt'").fetchall()
    except sqlite3.OperationalError:       # (a database without the columns)
        broken = con.execute("SELECT path, 0 FROM files WHERE verdict='corrupt'").fetchall()
    for p, restored in broken:
        k = (fs or {}).get("files", {}).get(key_of(p)) if ctx is not None else ("", "arr")
        if k is None:
            corrupt_unknown += 1
        elif k[1] != "arr":
            corrupt_unlinked += 1
        elif restored:
            corrupt_restored += 1
    runs = []
    tsum = {"probe": [0.0, 0], "deep": [0.0, 0], "hash": [0.0, 0], "bytes": [0, 0.0]}
    # scans only: a short run of new downloads isn't the "last scan", nor part of the history
    for r in con.execute("SELECT * FROM runs WHERE COALESCE(status,'') != 'outside_hours' AND kind IS NULL "
                         "ORDER BY id DESC LIMIT 60").fetchall()[::-1]:
        try:
            st = json.loads(r["stats"] or "{}")
        except json.JSONDecodeError:
            st = {}
        outs = st.get("outcomes") or []
        tm = st.get("time") or {}
        if tm:
            tsum["probe"][0] += tm.get("probe", 0); tsum["probe"][1] += st.get("probed", 0)
            tsum["deep"][0] += tm.get("deep", 0); tsum["deep"][1] += st.get("deep_checked", 0)
            ht = tm.get("hash", 0) + tm.get("verify", 0)
            tsum["hash"][0] += ht; tsum["hash"][1] += st.get("fingerprinted", 0) + st.get("verified", 0)
            tsum["bytes"][0] += st.get("bytes_hashed", 0); tsum["bytes"][1] += ht
        runs.append({"id": r["id"], "started": r["started"], "ended": r["ended"], "mode": r["mode"],
                     "status": r["status"] or "completed", "reason": r["reason"] or "", "resume_at": r["resume_at"],
                     "updated": r["updated"], "unchecked": st.get("unchecked"), "deep_left": st.get("deep_left"),
                     "abandoned": st.get("abandoned", 0),
                     "probed": st.get("probed", 0), "deep": st.get("deep_checked", 0),
                     "new_corrupt": len(st.get("new_corrupt") or []), "new_suspect": len(st.get("new_suspect") or []),
                     "replaced": sum(1 for o in outs if o.get("outcome") == "replaced"),
                     "minutes": st.get("minutes", 0), "cancelled": st.get("cancelled", False)})
    timing = {k: (v[0] / v[1] if v[1] else None) for k, v in tsum.items() if k != "bytes"}
    timing["hash_mb_s"] = (tsum["bytes"][0] / 1e6 / tsum["bytes"][1]) if tsum["bytes"][1] else None
    backlog = {
        "unchecked": con.execute("SELECT COUNT(*) FROM files WHERE probe_status IS NULL").fetchone()[0],
        "deep_left": con.execute("SELECT COUNT(*) FROM files WHERE probe_status IN ('ok','suspect') "
                                 "AND deep_status IS NULL").fetchone()[0],
        "risky_next": _risky_next(con),
        "hash_left_bytes": con.execute("SELECT COALESCE(SUM(size),0) FROM files WHERE hash IS NULL "
                                       "AND verdict IN ('ok','pending')").fetchone()[0],
    }
    acts = {s: n for s, n in con.execute("SELECT status, COUNT(*) FROM actions GROUP BY 1")}
    try:
        stuck = con.execute(CONFIRM_STUCK_SQL, (now() - 86400,)).fetchone()[0]
    except sqlite3.OperationalError:       # (a database without the columns)
        stuck = 0
    attention = [dict(a) for a in con.execute(
        "SELECT * FROM actions WHERE status='needs_attention' OR (strike>=2 AND status IN ('pending','replaced')) "
        "ORDER BY created DESC")]
    in_progress = [dict(a) for a in con.execute(
        "SELECT * FROM actions WHERE status IN ('pending','replaced','in_progress') ORDER BY created DESC")]
    qsize = 0
    qcount = 0
    for a in con.execute("SELECT quarantine_path FROM actions WHERE quarantine_path IS NOT NULL "
                         "AND status NOT IN ('purged','restored','rolled_back')"):
        qcount += 1
        try:
            qsize += os.path.getsize(a[0])
        except OSError:
            pass
    hashed = con.execute("SELECT COUNT(*) FROM files WHERE hash IS NOT NULL").fetchone()[0]
    bitrot = con.execute(BITROT_SQL).fetchone()[0]
    junk = {k: n for k, n in con.execute("SELECT kind, COUNT(*) FROM junk GROUP BY 1")}
    return {"generated": now(), "files": tot[0], "bytes": tot[1], "counts": counts, "probed": probed,
            "timing": timing, "backlog": backlog,
            "hashed": hashed, "bitrot": bitrot, "junk": junk, "corrupt_unlinked": corrupt_unlinked,
            "corrupt_unknown": corrupt_unknown, "corrupt_restored": corrupt_restored,
            "deep": deep, "libraries": libraries, "runs": runs, "actions": acts, "attention": attention,
            "in_progress": in_progress, "quarantine_count": qcount, "quarantine_bytes": qsize,
            "confirm_stuck": stuck,
            "drives": smart.latest(con)}


def flagged_rows(con, verdicts=("corrupt", "suspect"), limit: int | None = None) -> list[dict]:
    q = ",".join("?" * len(verdicts))
    sql = f"SELECT * FROM files WHERE verdict IN ({q}) ORDER BY verdict, mtime DESC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    out = []
    for r in con.execute(sql, verdicts):
        out.append({"verdict": r["verdict"], "path": r["path"], "size": r["size"], "modified": r["mtime"],
                    "problem": problem_text(r), "checked": r["deep_at"] or r["probe_at"]})
    return out


def whole_file_lines(r) -> list[str]:
    """What reading the whole file found, and when; and why the last read failed, if it did."""
    out = []
    if r["hash_status"]:
        when = fmt_ts(r["hash_at"]) if r["hash_at"] else "to be read again" if r["hash_again"] else "read earlier"
        out.append(f"Whole file ({when}): {r['hash_status']} {r['hash_detail'] or ''}".rstrip())
    if store.read_error(r):
        out.append(f"Whole file ({fmt_ts(r['hash_error_at'])}): {store.read_error(r)}")
    return out or ["Whole file: not yet"]


def problem_text(r) -> str:
    parts = []
    if r["probe_status"] not in (None, "ok"):
        parts.append(r["probe_detail"] or r["probe_status"])
    if r["deep_status"] not in (None, "ok"):
        parts.append(r["deep_detail"] or r["deep_status"])
    if r["plex_flag"]:
        parts.append(r["plex_flag"])
    keys = r.keys()
    for col, st in (("hash_detail", "hash_status"), ("meta_detail", "meta_status")):
        if col in keys and r[col] and r[st] in ("suspect", "corrupt"):
            parts.append(r[col])
    parts.append(store.read_error(r))
    if r["user_override"] == "replace":
        parts.append("marked for replacement by you")
    said: list = []                   # (two checks can find the same thing: said once)
    for p in parts:
        said += [s for s in (p or "").split("; ") if s and s not in said]
    return "; ".join(said)


# ---------------------------------------------------------------------------- CSV

def export_csv(con, path: str, what: str = "flagged") -> int:
    """what: 'flagged' (corrupt+suspect files), 'all' (every file), 'replacements', 'runs'."""
    n = 0
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if what in ("flagged", "all"):
            w.writerow(["verdict", "path", "size_bytes", "modified", "last_checked", "problem"])
            rows = con.execute("SELECT * FROM files" + ("" if what == "all" else
                               " WHERE verdict IN ('corrupt','suspect')") + " ORDER BY path")
            for r in rows:
                w.writerow([r["verdict"] or "unchecked", r["path"], r["size"], fmt_ts(r["mtime"]),
                            fmt_ts(r["deep_at"] or r["probe_at"]), problem_text(r)])
                n += 1
        elif what == "replacements":
            w.writerow(["id", "item", "status", "strike", "created", "updated", "original_path",
                        "quarantine_path", "new_path", "reason", "note"])
            for a in con.execute("SELECT * FROM actions ORDER BY id"):
                w.writerow([a["id"], a["label"], a["status"], a["strike"], fmt_ts(a["created"]), fmt_ts(a["updated"]),
                            a["path"], a["quarantine_path"], a["new_path"], a["reason"], a["note"]])
                n += 1
        elif what == "junk":
            w.writerow(["kind", "path", "size_bytes", "modified", "first_seen"])
            for j in con.execute("SELECT * FROM junk ORDER BY kind, path"):
                w.writerow([j["kind"], j["path"], j["size"], fmt_ts(j["mtime"]), fmt_ts(j["first_seen"])])
                n += 1
        elif what == "runs":
            w.writerow(["started", "ended", "mode", "quick_checks", "deep_checks", "new_corrupt", "new_suspect",
                        "replaced", "minutes"])
            for r in summary(con)["runs"]:
                w.writerow([fmt_ts(r["started"]), fmt_ts(r["ended"]), r["mode"], r["probed"], r["deep"],
                            r["new_corrupt"], r["new_suspect"], r["replaced"], r["minutes"]])
                n += 1
    return n


# ---------------------------------------------------------------------------- SVG charts

def _e(s) -> str:
    return html.escape(str(s), quote=True)


def svg_segmented(parts: list[tuple[str, float, str]], width=640, height=28) -> str:
    """One whole split into parts (verdict breakdown). 2px surface gaps, 4px corners."""
    total = sum(v for _, v, _ in parts) or 1
    x, out = 0.0, []
    shown = [(l, v, c) for l, v, c in parts if v > 0]
    gap = 2
    avail = width - gap * (len(shown) - 1)
    for i, (label, v, color) in enumerate(shown):
        w = max(1.0, avail * v / total)
        out.append(f'<rect x="{x:.1f}" y="0" width="{w:.1f}" height="{height}" rx="4" fill="{color}">'
                   f'<title>{_e(label)}: {v:,.0f} ({100 * v / total:.1f}%)</title></rect>')
        x += w + gap
    return (f'<svg class="chart" viewBox="0 0 {width} {height}" width="100%" preserveAspectRatio="none" '
            f'style="height:{height}px" role="img" aria-label="Verdict breakdown">{"".join(out)}</svg>')


def svg_library_bars(libs: list[dict], colors: dict, width=640) -> str:
    """One 100%-bar per library, segments by verdict."""
    row_h, bar_h, label_w = 44, 16, 0
    h = row_h * len(libs) + 4
    out = []
    for i, lib in enumerate(libs):
        y = i * row_h
        total = lib["total"] or 1
        name = f"{lib['root']}" + (f"  ·  {lib['service']}" if lib["service"] else "")
        out.append(f'<text x="0" y="{y + 13}" class="lbl">{_e(name)}</text>'
                   f'<text x="{width}" y="{y + 13}" class="lbl num" text-anchor="end">{lib["total"]:,} files</text>')
        x = 0.0
        parts = [(VERDICT_LABEL[k], lib["counts"].get(k, 0), colors[k]) for k in VERDICT_ORDER if lib["counts"].get(k, 0)]
        avail = width - 2 * (len(parts) - 1)
        for label, v, c in parts:
            w = max(1.0, avail * v / total)
            out.append(f'<rect x="{x:.1f}" y="{y + 20}" width="{w:.1f}" height="{bar_h}" rx="4" fill="{c}">'
                       f'<title>{_e(label)}: {v:,} ({100 * v / total:.1f}%)</title></rect>')
            x += w + 2
    return f'<svg class="chart" viewBox="0 0 {width} {h}" width="100%" role="img" aria-label="Per-library breakdown">{"".join(out)}</svg>'


def svg_columns(runs: list[dict], series: list[tuple[str, str, str]], width=640, height=200) -> str:
    """Grouped columns per run (counts per night). series: (key, label, color)."""
    if not runs:
        return '<p class="muted">No runs yet.</p>'
    pad_l, pad_b, pad_t = 34, 22, 8
    pw, ph = width - pad_l, height - pad_b - pad_t
    vmax = max([1] + [r[k] for r in runs for k, _, _ in series])
    step = _nice_step(vmax)
    top = step * -(-vmax // step)
    out = []
    for i in range(0, int(top) + 1, int(step)):
        y = pad_t + ph - ph * i / top
        out.append(f'<line x1="{pad_l}" x2="{width}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>'
                   f'<text x="{pad_l - 6}" y="{y + 4:.1f}" class="tick" text-anchor="end">{i}</text>')
    band = pw / len(runs)
    bw = min(12.0, max(2.0, (band - 4) / len(series) - 2))
    for j, r in enumerate(runs):
        x0 = pad_l + j * band + (band - (bw + 2) * len(series)) / 2
        for si, (k, label, color) in enumerate(series):
            v = r[k]
            if v <= 0:
                continue
            bh = ph * v / top
            x = x0 + si * (bw + 2)
            y = pad_t + ph - bh
            rr = min(4.0, bw / 2, bh)
            out.append(f'<path d="M{x:.1f},{pad_t + ph:.1f} V{y + rr:.1f} Q{x:.1f},{y:.1f} {x + rr:.1f},{y:.1f} '
                       f'H{x + bw - rr:.1f} Q{x + bw:.1f},{y:.1f} {x + bw:.1f},{y + rr:.1f} V{pad_t + ph:.1f} Z" '
                       f'fill="{color}"><title>{fmt_ts(r["started"], False)}: {v} {_e(label.lower())}</title></path>')
    for j in _label_idx(len(runs), 6):
        x = pad_l + j * band + band / 2
        out.append(f'<text x="{x:.1f}" y="{height - 6}" class="tick" text-anchor="middle">'
                   f'{dt.datetime.fromtimestamp(runs[j]["started"]):%b %d}</text>')
    out.append(f'<line x1="{pad_l}" x2="{width}" y1="{pad_t + ph}" y2="{pad_t + ph}" class="axis"/>')
    return f'<svg class="chart" viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="Problems per night">{"".join(out)}</svg>'


def svg_line(points: list[tuple[float, float]], color: str, width=640, height=180, ylabel="%") -> str:
    """Single series line (e.g. deep-check coverage %) with an end label."""
    if len(points) < 2:
        return '<p class="muted">Needs at least two runs.</p>'
    pad_l, pad_b, pad_t, pad_r = 34, 22, 10, 44
    pw, ph = width - pad_l - pad_r, height - pad_b - pad_t
    x0, x1 = points[0][0], points[-1][0]
    span = (x1 - x0) or 1
    out = []
    for i in (0, 25, 50, 75, 100):
        y = pad_t + ph - ph * i / 100
        out.append(f'<line x1="{pad_l}" x2="{pad_l + pw}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>'
                   f'<text x="{pad_l - 6}" y="{y + 4:.1f}" class="tick" text-anchor="end">{i}</text>')
    pts = [(pad_l + pw * (t - x0) / span, pad_t + ph - ph * min(100, v) / 100) for t, v in points]
    d = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(pts))
    area = d + f" L{pts[-1][0]:.1f},{pad_t + ph:.1f} L{pts[0][0]:.1f},{pad_t + ph:.1f} Z"
    out.append(f'<path d="{area}" fill="{color}" fill-opacity="0.1"/>')
    out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')
    ex, ey = pts[-1]
    out.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="4" fill="{color}" class="ring"/>'
               f'<text x="{ex + 8:.1f}" y="{ey + 4:.1f}" class="lbl num">{points[-1][1]:.0f}{ylabel}</text>')
    for t, lab in ((x0, dt.datetime.fromtimestamp(x0)), (x1, dt.datetime.fromtimestamp(x1))):
        x = pad_l + pw * (t - x0) / span
        out.append(f'<text x="{x:.1f}" y="{height - 6}" class="tick" text-anchor="middle">{lab:%b %d}</text>')
    return f'<svg class="chart" viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="Coverage over time">{"".join(out)}</svg>'


def _nice_step(vmax: float) -> int:
    for s in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10000):
        if vmax / s <= 5:
            return s
    return int(vmax / 5) or 1


def _label_idx(n: int, k: int) -> list[int]:
    if n <= k:
        return list(range(n))
    return sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})


# ---------------------------------------------------------------------------- HTML report

CSS = """
:root{color-scheme:light;--surface:#fff;--page:#f9f9f9;--ink:#191919;--ink2:#666;--grid:#e7e7e7;--axis:#c2c2c2;--border:rgba(11,11,11,.1)}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--surface:#191919;--page:#0b0b0b;--ink:#efefef;--ink2:#9c9c9c;--grid:#303030;--axis:#474747;--border:rgba(255,255,255,.1)}}
body{font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--page);color:var(--ink);margin:0;padding:24px}
main{max-width:1000px;margin:0 auto}
h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 10px}
.muted{color:var(--ink2)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:16px;margin:12px 0}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:12px 14px}
.tile .v{font-size:24px;font-weight:600}.tile .l{color:var(--ink2);font-size:13px}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--grid);vertical-align:top}
th{color:var(--ink2);font-weight:600}td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
code{font-size:12px;word-break:break-all}
.legend{display:flex;flex-wrap:wrap;gap:14px;margin-top:8px;color:var(--ink2);font-size:13px}
.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px;vertical-align:-1px}
.badge{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600;color:#fff}
.badge.suspect{color:#0b0b0b}
svg.chart text{font:12px system-ui,"Segoe UI",sans-serif;fill:var(--ink2)}svg.chart .lbl{fill:var(--ink)}
svg.chart .grid{stroke:var(--grid);stroke-width:1}svg.chart .axis{stroke:var(--axis);stroke-width:1}
svg.chart .ring{stroke:var(--surface);stroke-width:2}.num{font-variant-numeric:tabular-nums}
"""


def _legend(items) -> str:
    return '<div class="legend">' + "".join(f'<span><i style="background:{c}"></i>{_e(l)}</span>' for l, c in items) + "</div>"


def _badge(v: str) -> str:
    return f'<span class="badge {v}" style="background:{STATUS.get(v, "#9c9c9c")}">{_e(VERDICT_LABEL.get(v, v))}</span>'


def build_html(con, ctx=None, title: str = "Library health report") -> str:
    s = summary(con, ctx)
    c = s["counts"]
    tot = s["files"] or 0
    tiles = [("Files in libraries", compact(tot), human_size(s["bytes"])),
             ("Quick-checked", f"{100 * s['probed'] / max(tot, 1):.0f}%", f"{s['probed']:,} files"),
             ("Deep-checked", f"{100 * s['deep'] / max(tot, 1):.0f}%", f"{s['deep']:,} files"),
             ("Checksummed", f"{100 * s['hashed'] / max(tot, 1):.0f}%", f"{s['hashed']:,} files"),
             ("Avg. deep check", f"{s['timing']['deep']:.1f} s" if s["timing"].get("deep") else "-", "per file"),
             ("Corrupt", f"{c['corrupt']:,}", corrupt_note(s)),
             ("Suspect", f"{c['suspect']:,}", "reported only"),
             ("Replacements in progress", f"{len(s['in_progress']):,}", ""),
             ("Needs attention", f"{len(s['attention']):,}", ""),
             ("Quarantine", human_size(s["quarantine_bytes"]), f"{s['quarantine_count']} files")]
    P = [f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
         f"<title>{_e(APP_NAME)}: {_e(title)}</title><style>{CSS}</style></head><body><main>",
         f"<h1>{_e(title)}</h1><div class=muted>{_e(APP_NAME)} {__version__} · generated {fmt_ts(s['generated'])}</div>",
         '<div class="tiles" style="margin-top:16px">' + "".join(
             f'<div class="tile"><div class="l">{_e(l)}</div><div class="v">{_e(v)}</div><div class="l">{_e(sub)}</div></div>'
             for l, v, sub in tiles) + "</div>"]
    parts = [(VERDICT_LABEL[k], c[k], STATUS[k]) for k in VERDICT_ORDER]
    P.append(f'<h2>Verdicts across {tot:,} files</h2><div class="card">{svg_segmented(parts)}'
             f'{_legend([(f"{l} {v:,}", col) for l, v, col in parts if v])}</div>')
    if s["libraries"]:
        P.append(f'<h2>By library</h2><div class="card">{svg_library_bars(s["libraries"], STATUS)}'
                 f'{_legend([(VERDICT_LABEL[k], STATUS[k]) for k in VERDICT_ORDER])}</div>')
    if s["runs"]:
        series = [("new_corrupt", "Corrupt found", SERIES[0]), ("replaced", "Replaced", SERIES[1])]
        P.append(f'<h2>Problems found and replaced per run</h2><div class="card">{svg_columns(s["runs"], series)}'
                 f'{_legend([(l, col) for _, l, col in series])}</div>')
        cov = coverage_points(con)
        if len(cov) >= 2:
            P.append(f'<h2>Deep-check coverage over time (%)</h2><div class="card">{svg_line(cov, SERIES[0])}</div>')
    if s["attention"]:
        P.append("<h2>Needs attention</h2><div class=card><table><tr><th>#</th><th>Item</th><th>Why</th><th>Note</th></tr>")
        for a in s["attention"]:
            P.append(f"<tr><td class=num>{a['id']}</td><td>{_e(a['label'] or a['path'])}</td>"
                     f"<td>{_e((a['reason'] or '')[:160])}</td><td>{_e(a['note'] or '')}</td></tr>")
        P.append("</table></div>")
    if s["in_progress"]:
        P.append("<h2>Replacements in progress</h2><div class=card><table><tr><th>#</th><th>Item</th><th>Status</th><th>Since</th></tr>")
        for a in s["in_progress"]:
            st = {"replaced": "downloaded, waiting for its check", "in_progress": "not finished yet"}.get(
                a["status"], "waiting for download")
            P.append(f"<tr><td class=num>{a['id']}</td><td>{_e(a['label'] or a['path'])}</td><td>{st}</td>"
                     f"<td>{fmt_ts(a['created'])}</td></tr>")
        P.append("</table></div>")
    rows = flagged_rows(con, limit=500)
    if rows:
        P.append(f"<h2>Flagged files ({c['corrupt'] + c['suspect']:,})</h2><div class=card><table>"
                 "<tr><th>Verdict</th><th>File</th><th class=num>Size</th><th>Problem</th></tr>")
        for r in rows:
            P.append(f"<tr><td>{_badge(r['verdict'])}</td><td><code>{_e(r['path'])}</code></td>"
                     f"<td class=num>{human_size(r['size'])}</td><td>{_e(r['problem'][:260])}</td></tr>")
        P.append("</table></div>")
    junk_rows = con.execute("SELECT * FROM junk ORDER BY kind, path LIMIT 500").fetchall()
    if junk_rows:
        P.append(f"<h2>Junk and leftover files ({sum(s['junk'].values()):,})</h2><div class=card><table>"
                 "<tr><th>Kind</th><th>File</th><th class=num>Size</th></tr>")
        for j in junk_rows:
            kind = "program / shortcut" if j["kind"] == "dangerous" else "leftover download"
            P.append(f"<tr><td>{_e(kind)}</td><td><code>{_e(j['path'])}</code></td><td class=num>{human_size(j['size'])}</td></tr>")
        P.append("</table></div>")
    if s["drives"]:
        P.append("<h2>Drive health</h2><div class=card><table><tr><th>Disk</th><th>Model</th><th>Status</th><th>Detail</th></tr>")
        for d in s["drives"]:
            said, colour = drives.look(d)
            P.append(f"<tr><td>{_e(d['disk'])}</td><td>{_e(drives.model_name(d['state']))}</td><td><span class=badge "
                     f"style='background:{STATUS[colour]};{'color:#0b0b0b' if colour == 'suspect' else ''}'>{_e(said)}</span>"
                     f"</td><td>{_e(d['detail'])}</td></tr>")
        P.append("</table></div>")
    if s["runs"]:
        P.append("<h2>Recent runs</h2><div class=card><table><tr><th>Started</th><th>Mode</th><th class=num>Quick</th>"
                 "<th class=num>Deep</th><th class=num>Corrupt found</th><th class=num>Replaced</th><th class=num>Minutes</th></tr>")
        for r in s["runs"][::-1][:20]:
            P.append(f"<tr><td>{fmt_ts(r['started'])}</td><td>{_e(r['mode'])}</td><td class=num>{r['probed']:,}</td>"
                     f"<td class=num>{r['deep']:,}</td><td class=num>{r['new_corrupt']}</td><td class=num>{r['replaced']}</td>"
                     f"<td class=num>{r['minutes']}</td></tr>")
        P.append("</table></div>")
    P.append("</main></body></html>")
    return "\n".join(P)


def coverage_points(con) -> list[tuple[float, float]]:
    """(run end time, % of files deep-checked by then), reconstructed from check timestamps."""
    runs = [r[0] for r in con.execute("SELECT ended FROM runs WHERE ended IS NOT NULL AND kind IS NULL "
                                      "AND COALESCE(status,'') != 'outside_hours' ORDER BY id")]
    tot = con.execute("SELECT COUNT(*) FROM files").fetchone()[0] or 1
    out = []
    for t in runs[-60:]:
        n = con.execute("SELECT COUNT(*) FROM files WHERE deep_at IS NOT NULL AND deep_at <= ?", (t,)).fetchone()[0]
        out.append((t, 100 * n / tot))
    return out


def export_html(con, path: str, ctx=None) -> str:
    with open(path, "w", encoding="utf-8") as f:
        f.write(build_html(con, ctx))
    return path


def write_latest(con, ctx=None) -> str:
    d = paths.report_dir()
    name = os.path.join(d, f"{dt.datetime.now():%Y-%m-%d_%H%M}.html")
    export_html(con, name, ctx)
    export_html(con, os.path.join(d, "latest.html"), ctx)
    dated = sorted(f for f in os.listdir(d) if re.match(r"\d{4}-\d\d-\d\d_\d{4}\.html$", f))
    for old in dated[:-60]:
        try:
            os.remove(os.path.join(d, old))
        except OSError:
            pass
    return name

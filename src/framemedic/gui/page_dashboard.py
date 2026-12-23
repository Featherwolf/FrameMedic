from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget, QHeaderView, QAbstractItemView)

from .. import engine, reports, store
from ..util import compact, fmt_ts, human_size
from . import charts
from .run_panel import RunPanel
from .widgets import Card, StatTile, banner, page_header, page_scroll, plain_tip

VERDICT_KEYS = reports.VERDICT_ORDER
LABEL = reports.VERDICT_LABEL


def _since(when: str) -> str:
    """'11:40' today, 'yesterday 23:40', or the date and time."""
    import datetime as dt
    try:
        t = dt.datetime.strptime(when, "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return ""
    days = (dt.date.today() - t.date()).days
    return f"{t:%H:%M}" if days == 0 else f"yesterday {t:%H:%M}" if days == 1 else f"{t:%Y-%m-%d %H:%M}"


def brake_banner_text(text: str) -> str:
    """The safety brake as a short notice: since when, what's paused and why, then what to do; the kind of error
    it's about on a line of its own (in full in the tooltip, see brake_banner_tip)."""
    import html
    v = engine.brake_view(text)
    since = _since(v["when"])
    head = f"<b>Safety brake on{' since ' + since if since else ''}:</b> replacements and automatic deletions are paused"
    if v["kind"] == "other":
        out = f"{head}. {html.escape(v['why'])}"
    else:
        out = f"{head} because {html.escape(v['why'])}. {html.escape(v['todo'])}"
    if v["error"]:
        err = v["error"] if len(v["error"]) <= 120 else v["error"][:117] + "..."
        out += f"<br><span style='font-size:8.5pt'>Kind of error: <i>{html.escape(err)}</i></span>"
    return out


def brake_files_target(text: str) -> str:
    """Where Show the files goes: for a same-error brake, the flagged files whose problem contains the longest
    plain part of the error (the kind of error has its numbers as #); otherwise every corrupt file."""
    import re
    v = engine.brake_view(text)
    if v["kind"] == "same" and v["error"]:
        parts = sorted((p.strip() for p in re.split(r"[#@\[\]()]", v["error"])), key=len, reverse=True)
        if parts and len(parts[0]) >= 8:
            return "files:search:" + parts[0]
    return "files:corrupt"


def brake_banner_tip(text: str) -> str:
    """The kind of error in full (the notice shortens a long one), as rich text with everything escaped: Qt
    would otherwise guess, and the text comes from ffmpeg's output."""
    import html
    e = engine.brake_view(text)["error"]
    return f"<p>Kind of error (numbers shown as #): {html.escape(e)}</p>" if e else ""


class DashboardPage(QWidget):
    export_requested = Signal(str)       # "html" | "pdf" | "csv-flagged" | ...
    navigate = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(24, 20, 24, 24)
        lay.setSpacing(12)

        top = QHBoxLayout()
        self.header = page_header("Library health", " ")
        self.sub = self.header.findChildren(QLabel)[1]
        top.addWidget(self.header, 1)
        exp = QPushButton("Export report")
        m = QMenu(exp)
        for key, text in (("html", "HTML report"), ("pdf", "PDF report"), ("csv-flagged", "CSV: flagged files"),
                          ("csv-all", "CSV: every file"), ("csv-replacements", "CSV: replacements"),
                          ("csv-runs", "CSV: run history"), ("csv-junk", "CSV: junk & leftovers")):
            m.addAction(text, lambda k=key: self.export_requested.emit(k))
        exp.setMenu(m)
        top.addWidget(exp, 0, Qt.AlignTop)
        lay.addLayout(top)

        self.banners = QVBoxLayout()
        lay.addLayout(self.banners)
        self.setup_card = Card("Setup check", "Things that are wrong with the setup, or could be better")
        self.setup_rows = QVBoxLayout()
        self.setup_rows.setSpacing(6)
        self.setup_card.lay.addLayout(self.setup_rows)
        self.setup_card.hide()          # the Setup check lives in the sidebar now

        grid = QGridLayout()
        grid.setSpacing(12)
        self.tiles = {}
        for i, (k, label) in enumerate((("files", "Files in libraries"), ("probed", "Quick-checked"),
                                        ("deep", "Deep-checked"), ("hashed", "Checksummed"),
                                        ("corrupt", "Corrupt"), ("suspect", "Suspect"),
                                        ("progress", "Replacements in progress"), ("attention", "Needs attention"),
                                        ("speed", "Avg. scan time"), ("quarantine", "Quarantine"),
                                        ("junk", "Junk & leftovers"))):
            t = StatTile(label)
            self.tiles[k] = t
            grid.addWidget(t, i // 4, i % 4)
        for col in range(4):
            grid.setColumnStretch(col, 1)      # four equal columns
        self.tiles["speed"].setToolTip("Average deep-check time per file, and how long the rest will take.")
        jb = QPushButton("Review \u203a")
        jb.setObjectName("link")                 # a link, so this tile is as tall as the others
        jb.setCursor(Qt.PointingHandCursor)
        jb.clicked.connect(lambda: self.review_junk and self.review_junk())
        self.tiles["junk"].layout().insertWidget(3, jb, 0, Qt.AlignLeft)   # above the tile's end stretch
        self.junk_btn = jb
        self.review_junk = None
        lay.addLayout(grid)

        self.run_panel = RunPanel()            # the run going on now (hidden otherwise)
        lay.addWidget(self.run_panel)

        c = Card("Verdicts", "Every file's latest result")
        self.seg = charts.SegmentedBar()
        self.seg_legend = charts.Legend()
        c.add(self.seg)
        c.add(self.seg_legend)
        lay.addWidget(c)

        c = Card("By library", "Share of each library in each state")
        self.libs = charts.LibraryBars()
        c.add(self.libs)
        c.add(charts.Legend([(LABEL[k], k) for k in VERDICT_KEYS]))
        lay.addWidget(c)

        row = QHBoxLayout()
        row.setSpacing(12)
        c1 = Card("Problems found and replaced", "Per run")
        self.cols = charts.ColumnChart()
        c1.add(self.cols)
        c1.add(charts.Legend([("Corrupt found", "s0"), ("Replaced", "s1")]))
        c2 = Card("Deep-check coverage", "Share of files deep-checked so far (%)")
        self.line = charts.LineChart()
        c2.add(self.line)
        c1.lay.addStretch(1)
        c2.lay.addStretch(1)
        row.addWidget(c1, 1)
        row.addWidget(c2, 1)
        lay.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(12)
        self.attn_card = Card("Needs attention", "Items it won't retry on its own")
        self.attn = QTableWidget(0, 3)
        self.attn.setHorizontalHeaderLabels(["Item", "Why", "Note"])
        self._table(self.attn)
        from .tables import setup_table
        self.attn_cw = setup_table(self.attn, "dashboard_attention")
        self.attn_card.add(self.attn)
        self.drive_card = Card("Drive health", "")
        self.drive_lbl = QLabel("No drive check yet")
        self.drive_lbl.setWordWrap(True)
        self.drive_lbl.setTextFormat(Qt.RichText)
        self.drive_card.add(self.drive_lbl)
        go = QPushButton("Open Drives")
        go.clicked.connect(lambda: self.navigate.emit("drives"))
        self.drive_card.add(go)
        self.drive_card.lay.addStretch(1)            # (the card beside it can be taller)
        row2.addWidget(self.attn_card, 2)
        row2.addWidget(self.drive_card, 1)
        lay.addLayout(row2)
        lay.addStretch(1)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(page_scroll(inner))
        self.on_release_brake = None
        self.brake_shown = ""
        self.start_first_scan = None
        self.open_update = None
        self.update_info = None
        self._show_all_banners = False
        self.refresh_again = None
        self.findings: list[dict] = []       # the Setup check's results (worked out in the background)
        self.fix_task = None
        self.dismiss_tip = None
        self.fix_task = None
        self.on_refresh_request = None

    @staticmethod
    def _table(t: QTableWidget):
        t.verticalHeader().hide()
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setMinimumHeight(150)

    def _fill_speed(self, s):
        from .. import advisor, settings as settings_mod
        t = s.get("timing") or {}
        if not t.get("deep") and not t.get("probe"):
            self.tiles["speed"].set("-", "measured after the first run")
            return
        main = f"{t['deep']:.1f} s" if t.get("deep") else f"{t['probe']:.1f} s"
        bits = []
        if t.get("deep") and t.get("probe"):
            bits.append(f"quick check {t['probe']:.1f} s")
        nights = advisor.estimate_nights(s, settings_mod.load())
        left = (s.get("backlog") or {}).get("deep_left", 0)
        if nights is not None:
            bits.append(f"~{max(1, round(nights))} night{'s' if round(nights) != 1 else ''} for {left:,} left"
                        if nights >= 0.5 else "backlog done tonight")
        elif t.get("deep") and not left:
            bits.append("deep backlog done")
        risky = (s.get("backlog") or {}).get("risky_next", 0)
        if risky:
            bits.append(f"{risky:,} with warning signs go first")
        if t.get("hash_mb_s"):
            bits.append(f"checksums {t['hash_mb_s']:.0f} MB/s")
        self.tiles["speed"].set(main + (" per file" if t.get("deep") else ""), "  ·  ".join(bits))

    MAX_BANNERS = 3
    NOTICE_ORDER = {"err": 0, "warn": 1, "update": 2, "info": 3, "tip": 4}
    PAGE_BUTTONS = {"connections": "Open Connections", "settings": "Open Settings", "drives": "Open Drives",
                    "logs": "Open Activity log", "settings:tools": "Open Tools", "fix:task": "Point it here",
                    "fix:task-create": "Set it up", "about": "Open About", "replacements": "Open Replacements"}

    @classmethod
    def page_button(cls, page: str | None) -> str:
        """The button for a notice's page ("settings:<section>" opens Settings at that section), or ""."""
        if not page:
            return ""
        if page in cls.PAGE_BUTTONS:
            return cls.PAGE_BUTTONS[page]
        return "Open Settings" if page.startswith("settings:") else ""

    def _finding_notices(self) -> list:
        """Setup check results as notices: problems, warnings and tips, each with its button."""
        out = []
        for f in self.findings:
            kind = {"problem": "err", "warning": "warn", "tip": "tip"}.get(f["level"], "info")
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(6)
            label = ("Tip: " if f["level"] == "tip" else "") + f["text"]
            h.addWidget(banner(label, {"err": "err", "warn": "warn"}.get(kind, "info")), 1)
            page = f.get("page")
            label = self.page_button(page)
            if label:
                b = QPushButton(label)
                if page in ("fix:task", "fix:task-create"):
                    b.clicked.connect(lambda: self.fix_task and self.fix_task())
                else:
                    b.clicked.connect(lambda _=False, p=page: self.navigate.emit(p))
                h.addWidget(b, 0, Qt.AlignVCenter)
            if f["level"] == "tip" and f.get("id"):
                x = QPushButton("\u2715")
                x.setObjectName("dismiss")
                x.setFixedSize(26, 26)
                x.setToolTip("Dismiss this tip; it won't come back")
                x.clicked.connect(lambda _=False, tid=f["id"]: self.dismiss_tip and self.dismiss_tip(tid))
                h.addWidget(x, 0, Qt.AlignVCenter)
            out.append((kind, w))
        return out

    def _show_notices(self, notices):
        """At most MAX_BANNERS, most serious first (problems, warnings, updates, then information). The
        rest wait their turn and move up as the ones above are cleared."""
        notices = sorted(notices, key=lambda n: self.NOTICE_ORDER.get(n[0], 9))     # stable: keeps order
        shown = notices if self._show_all_banners else notices[:self.MAX_BANNERS]
        for _kind, w in shown:
            self.banners.addWidget(w)
        for _kind, w in notices[len(shown):]:
            w.hide()
            w.deleteLater()
        extra = len(notices) - self.MAX_BANNERS
        if extra > 0:
            more = QPushButton("Show fewer notices" if self._show_all_banners else
                               f"{extra} more notice{'s' if extra != 1 else ''}: they move up as these are "
                               "cleared. Show all")
            more.setObjectName("link")
            more.setFlat(True)
            more.setCursor(Qt.PointingHandCursor)
            more.clicked.connect(self._toggle_all_banners)
            self.banners.addWidget(more)
        elif self._show_all_banners:
            self._show_all_banners = False

    def _toggle_all_banners(self):
        self._show_all_banners = not self._show_all_banners
        self.refresh_again and self.refresh_again()

    def _run_status(self, s, running: bool):
        """A banner explaining the last run when it didn't simply finish."""
        import datetime as dt
        from .. import active_hours, settings as settings_mod
        if running or not s["runs"]:
            return None
        r = s["runs"][-1]
        st = r["status"]
        if st in ("completed", "", None):
            return None
        sch = settings_mod.load()["schedule"]
        nxt = active_hours.next_start(dt.datetime.now(), sch["start_at"]) if sch.get("enabled") else None
        left = []
        if r.get("unchecked"):
            left.append(f"{r['unchecked']:,} files not quick-checked yet")
        if r.get("deep_left"):
            left.append(f"{r['deep_left']:,} waiting for a deep check")
        left_txt = (" Still to do: " + " and ".join(left) + ".") if left else ""
        done = f"{r['probed']:,} quick and {r['deep']:,} deep checks done in that scan"
        if st == "paused":
            when = fmt_ts(r["resume_at"]) if r.get("resume_at") else "the next run"
            return banner(f"The last scan paused at {fmt_ts(r['ended'])} when active hours ended ({done})."
                          f"{left_txt} It resumes at {when}.", "info")
        if st == "interrupted":
            when = f"at {fmt_ts(nxt.timestamp())}" if nxt else "the next time you press Run now"
            return banner(f"The last scan was interrupted around {fmt_ts(r['ended'])} (app closed or PC restarted). "
                          f"Progress is saved; it carries on {when}."
                          f"{left_txt}", "warn")
        if st == "stopped":
            when = f"at {fmt_ts(nxt.timestamp())}" if nxt else "the next time you press Run now"
            return banner(f"You stopped the last scan at {fmt_ts(r['ended'])} ({done}). It carries on {when}."
                          f"{left_txt}", "info")
        if st == "running" and not engine.run_active():
            st = "interrupted"
            r = {**r, "ended": r.get("updated")}
        if st == "interrupted":
            when = f"at {fmt_ts(nxt.timestamp())}" if nxt else "the next time you press Run now"
            return banner(f"The last scan was interrupted around {fmt_ts(r['ended'])} (app closed or PC restarted). "
                          f"Progress is saved; it carries on {when}."
                          f"{left_txt}", "warn")
        return None             # a run in progress: the run panel below shows it

    def refresh(self, con, ctx=None, mode: str = "report", running: bool = False):
        s = reports.summary(con, ctx, resolve=False)     # (folders are worked out in the background, never here)
        c, tot = s["counts"], s["files"] or 0
        last = s["runs"][-1] if s["runs"] else None
        sub = (f"Last run {fmt_ts(last['started'])}, {last['minutes']} min" if last else "No runs yet") + \
              f"  ·  Mode: {'Auto-replace' if mode == 'replace' else 'Report only'}"
        self.sub.setText(sub)

        while self.banners.count():
            w = self.banners.takeAt(0).widget()
            if w:
                w.hide()            # gone straight away, not only when Qt gets round to deleting it
                w.deleteLater()
        notices: list[tuple[str, QWidget]] = []      # (kind, widget); shown by kind, then in this order
        tools = ctx.tools if ctx is not None else {}
        drive_checks = bool(ctx.settings.get("smart", {}).get("enabled", True)) if ctx is not None else True
        for prob in engine.tool_problems(tools, drive_checks):
            links = " or ".join(f"<a href='{u}'>{t}</a>" for t, u in prob["links"])
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(banner(f"<b>{prob['tool']} not found.</b> {prob['why']} Download it from {links}, or "
                               f"use <i>Set location</i> if it's installed elsewhere.",
                               prob["level"], rich=True), 1)
            go = QPushButton("Set location...")
            go.setToolTip("Installed somewhere unusual? Tell FrameMedic where it is")
            go.clicked.connect(lambda: self.navigate.emit("settings:tools"))
            h.addWidget(go)
            if prob["tool"] == "smartmontools":
                off = QPushButton("Drive settings")
                off.setToolTip("Settings > Integrity > Drive health: drive checks can be switched off")
                off.clicked.connect(lambda: self.navigate.emit("settings:Drive health"))
                h.addWidget(off)
            notices.append((prob["level"], w))
        if s["junk"].get("dangerous"):
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            n = s["junk"]["dangerous"]
            h.addWidget(banner(f"{n:,} program{'s' if n != 1 else ''} or shortcut{'s' if n != 1 else ''} found in "
                               "library folders: a common way malware hides in downloads.", "warn"), 1)
            rv = QPushButton("Review")
            rv.clicked.connect(lambda: self.review_junk and self.review_junk())
            h.addWidget(rv)
            notices.append(("warn", w))
        if s["bitrot"]:
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            n = s["bitrot"]
            h.addWidget(banner(f"{n:,} file{'s' if n != 1 else ''} changed although nothing modified "
                               f"{'them' if n != 1 else 'it'} (silent corruption).", "err"), 1)
            show = QPushButton("Show them")
            show.clicked.connect(lambda: self.navigate.emit("files:bitrot"))
            h.addWidget(show, 0, Qt.AlignVCenter)
            notices.append(("err", w))
        st_banner = self._run_status(s, running)
        if st_banner:
            notices.append(({"bannerErr": "err", "bannerWarn": "warn"}.get(st_banner.objectName(), "info"),
                            st_banner))
        b = engine.brake_message()
        self.brake_shown = ""
        if b:
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            bl = banner(brake_banner_text(b), "err", rich=True)
            bl.setToolTip(brake_banner_tip(b))
            h.addWidget(bl, 1)
            self.brake_shown = b            # what Release brake releases: never a newer brake you haven't seen
            show = QPushButton("Show the files")
            target = brake_files_target(b)
            show.setToolTip("The files flagged for this kind of error, on the Files page"
                            if target.startswith("files:search:") else "The corrupt files, on the Files page")
            show.clicked.connect(lambda _=False, t=target: self.navigate.emit(t))
            rel = QPushButton("Release brake")
            rel.clicked.connect(lambda: self.on_release_brake and self.on_release_brake())
            sett = QPushButton("Brake settings")
            sett.setToolTip("Settings > Replacement > Safety brake: switch it off, or change when it comes on")
            sett.clicked.connect(lambda: self.navigate.emit("settings:Safety brake"))
            for btn in (show, rel, sett):
                h.addWidget(btn, 0, Qt.AlignVCenter)
            notices.append(("err", w))
        has_libs = bool(ctx and ctx.cfg["general"]["roots"])
        if not tot and not has_libs and not any(f.get("text", "").startswith("No library folders yet")
                                                for f in self.findings):
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(banner("No library folders yet, so there's nothing to scan. Add Sonarr, Radarr or a folder.",
                               "warn"), 1)
            go = QPushButton("Open Connections")
            go.clicked.connect(lambda: self.navigate.emit("connections"))
            h.addWidget(go, 0, Qt.AlignVCenter)
            notices.append(("warn", w))
        elif s["probed"] == 0 and has_libs and not running:
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(banner("Ready for the first scan. A quick check of every file finds the obviously broken "
                               "ones within hours; deeper checks follow night by night.", "info"), 1)
            go = QPushButton("Start the first scan")
            go.setObjectName("primary")
            go.clicked.connect(lambda: self.start_first_scan and self.start_first_scan())
            h.addWidget(go)
            notices.append(("info", w))
        notices += self._finding_notices()
        if self.update_info:
            from .. import __version__
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(banner(f"FrameMedic {self.update_info['version']} is available (you have {__version__}).",
                               "info"), 1)
            up = QPushButton("See what's new and update")
            up.clicked.connect(lambda: self.open_update and self.open_update())
            h.addWidget(up)
            notices.append(("update", w))
        self._show_notices(notices)

        self.tiles["files"].set(compact(tot), human_size(s["bytes"]))
        self.tiles["probed"].set(f"{100 * s['probed'] / max(tot, 1):.0f}%", f"{s['probed']:,} files")
        self.tiles["deep"].set(f"{100 * s['deep'] / max(tot, 1):.0f}%", f"{s['deep']:,} files")
        self._fill_speed(s)
        self.tiles["hashed"].set(f"{100 * s['hashed'] / max(tot, 1):.0f}%",
                                 f"{s['hashed']:,} files" + (f", {s['bitrot']} changed" if s["bitrot"] else ""))
        nj = sum(s["junk"].values())
        self.junk_btn.setVisible(bool(nj))
        self.tiles["junk"].set(f"{nj:,}", f"{s['junk'].get('dangerous', 0)} programs/shortcuts" if nj else "none found")
        self.tiles["corrupt"].set(f"{c['corrupt']:,}", reports.corrupt_note(s))
        self.tiles["suspect"].set(f"{c['suspect']:,}", "reported only")
        self.tiles["progress"].set(f"{len(s['in_progress']):,}", "waiting for download or check")
        self.tiles["attention"].set(f"{len(s['attention']):,}", "")
        self.tiles["quarantine"].set(human_size(s["quarantine_bytes"]), f"{s['quarantine_count']} files")

        parts = [(LABEL[k], c[k], k) for k in VERDICT_KEYS]
        self.seg.set_parts(parts)
        self.seg_legend.set_items([(f"{LABEL[k]} {c[k]:,}", k) for k in VERDICT_KEYS if c[k]])
        self.libs.set_rows([((lib["root"] or "?") + (f"  ·  {lib['service']}" if lib["service"] else ""),
                             lib["total"], [(LABEL[k], lib["counts"].get(k, 0), k) for k in VERDICT_KEYS])
                            for lib in s["libraries"]])
        runs = s["runs"]
        self.cols.set_data([r["started"] for r in runs],
                           [("Corrupt found", 0, [r["new_corrupt"] for r in runs]),
                            ("Replaced", 1, [r["replaced"] for r in runs])])
        self.line.set_points(reports.coverage_points(con))

        self.attn.setRowCount(0)
        self.attn_cw.fit_soon()
        for a in s["attention"][:50]:
            i = self.attn.rowCount()
            self.attn.insertRow(i)
            for j, v in enumerate((a["label"] or os.path.basename(a["path"] or ""), (a["reason"] or "")[:200],
                                   a["note"] or "")):
                it = QTableWidgetItem(v)
                it.setToolTip(plain_tip(v))
                self.attn.setItem(i, j, it)
        self.attn_card.setVisible(bool(s["attention"]))

        found = s["drives"]
        if found:
            from .. import drives
            from . import theme
            items = [f"<span style='color:{theme.current['status'][colour]}'>●</span> {n} {said}"
                     for said, colour, n in drives.counts(found)]
            self.drive_lbl.setText(f"{drives.how_many(found)}, checked {fmt_ts(found[0]['at'])}<br>" + "<br>".join(items))
        else:
            self.drive_lbl.setText("No drive check yet. " + ("Each scan checks drive health first, or use Drives > Check "
                                                             "now." if drive_checks else "Use Drives > Check now."))

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget, QHeaderView, QAbstractItemView)

from .. import engine, reports, store
from ..util import compact, fmt_ts, human_size
from . import charts
from .widgets import Card, StatTile, banner, page_header, page_scroll

VERDICT_KEYS = reports.VERDICT_ORDER
LABEL = reports.VERDICT_LABEL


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
                          ("csv-runs", "CSV: run history")):
            m.addAction(text, lambda k=key: self.export_requested.emit(k))
        exp.setMenu(m)
        top.addWidget(exp, 0, Qt.AlignTop)
        lay.addLayout(top)

        self.banners = QVBoxLayout()
        lay.addLayout(self.banners)

        grid = QGridLayout()
        grid.setSpacing(12)
        self.tiles = {}
        for i, (k, label) in enumerate((("files", "Files in libraries"), ("probed", "Quick-checked"),
                                        ("deep", "Deep-checked"), ("corrupt", "Corrupt"),
                                        ("suspect", "Suspect"), ("progress", "Replacements in progress"),
                                        ("attention", "Needs attention"), ("quarantine", "Quarantine"))):
            t = StatTile(label)
            self.tiles[k] = t
            grid.addWidget(t, i // 4, i % 4)
        lay.addLayout(grid)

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
        self.attn_card.add(self.attn)
        self.drive_card = Card("Drive health", "")
        self.drive_lbl = QLabel("No drive check yet")
        self.drive_lbl.setWordWrap(True)
        self.drive_lbl.setTextFormat(Qt.RichText)
        self.drive_card.add(self.drive_lbl)
        go = QPushButton("Open Drives")
        go.clicked.connect(lambda: self.navigate.emit("drives"))
        self.drive_card.add(go)
        row2.addWidget(self.attn_card, 2)
        row2.addWidget(self.drive_card, 1)
        lay.addLayout(row2)
        lay.addStretch(1)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(page_scroll(inner))
        self.on_release_brake = None

    @staticmethod
    def _table(t: QTableWidget):
        t.verticalHeader().hide()
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        t.setShowGrid(False)
        t.setMinimumHeight(150)

    def refresh(self, con, ctx=None, mode: str = "report"):
        s = reports.summary(con, ctx)
        c, tot = s["counts"], s["files"] or 0
        last = s["runs"][-1] if s["runs"] else None
        sub = (f"Last run {fmt_ts(last['started'])}, {last['minutes']} min" if last else "No runs yet") + \
              f"  ·  Mode: {'Auto-replace' if mode == 'replace' else 'Report only'}"
        self.sub.setText(sub)

        while self.banners.count():
            w = self.banners.takeAt(0).widget()
            if w:
                w.deleteLater()
        b = engine.brake_message()
        if b:
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(banner("Safety brake is on: " + b, "err"), 1)
            rel = QPushButton("Release brake")
            rel.clicked.connect(lambda: self.on_release_brake and self.on_release_brake())
            h.addWidget(rel)
            self.banners.addWidget(w)
        if not tot:
            self.banners.addWidget(banner("No files yet. Add a Sonarr or Radarr connection under Connections, "
                                          "choose its library folders, then press Run now.", "warn"))

        self.tiles["files"].set(compact(tot), human_size(s["bytes"]))
        self.tiles["probed"].set(f"{100 * s['probed'] / max(tot, 1):.0f}%", f"{s['probed']:,} files")
        self.tiles["deep"].set(f"{100 * s['deep'] / max(tot, 1):.0f}%", f"{s['deep']:,} files")
        self.tiles["corrupt"].set(f"{c['corrupt']:,}", "eligible for replacement")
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
        for a in s["attention"][:50]:
            i = self.attn.rowCount()
            self.attn.insertRow(i)
            for j, v in enumerate((a["label"] or os.path.basename(a["path"] or ""), (a["reason"] or "")[:200],
                                   a["note"] or "")):
                it = QTableWidgetItem(v)
                it.setToolTip(v)
                self.attn.setItem(i, j, it)
        self.attn_card.setVisible(bool(s["attention"]))

        drives = s["drives"]
        if drives:
            n = {k: sum(1 for d in drives if d["status"] == k) for k in ("healthy", "warning", "failing", "unknown")}
            col = {"healthy": "ok", "warning": "suspect", "failing": "corrupt", "unknown": "pending"}
            from . import theme
            items = [f"<span style='color:{theme.current['status'][col[k]]}'>●</span> {v} {k}"
                     for k, v in n.items() if v]
            self.drive_lbl.setText(f"{len(drives)} disks, checked {fmt_ts(drives[0]['at'])}<br>" + "&nbsp;&nbsp; ".join(items))
        else:
            self.drive_lbl.setText("No drive check yet. Runs check drive health first, or use Drives > Check now.")

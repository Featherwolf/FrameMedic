from __future__ import annotations

import os
import subprocess

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import engine
from ..util import fmt_ts, human_size
from .widgets import Card, alert_row, confirm, error, info, page_header

STATUS_TEXT = {"pending": "Waiting for download", "replaced": "Downloaded, waiting for its check",
               "verified": "Replaced and verified", "superseded": "Replacement was bad too",
               "needs_attention": "Needs attention", "resolved": "Resolved", "restored": "Restored by you",
               "purged": "Quarantine cleared", "failed": "Failed"}
FILTERS = [("Open (in progress + attention)", ("pending", "replaced", "needs_attention")),
           ("Needs attention", ("needs_attention",)), ("Verified", ("verified",)),
           ("Everything", None)]


class ReplacementsPage(QWidget):
    changed = Signal()

    def __init__(self, get_con, get_ctx, parent=None):
        super().__init__(parent)
        self.get_con, self.get_ctx = get_con, get_ctx
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 16)
        lay.setSpacing(10)
        lay.addWidget(page_header(
            "Replacements & quarantine",
            "Each replaced file is first moved to a quarantine folder on the same drive, then Sonarr/Radarr delete "
            "their record and search for a new copy. Quarantined files are deleted automatically once a good "
            "replacement has passed its own check and the retention period is over."))
        self.alerts = QVBoxLayout()
        self.alerts.setSpacing(6)
        lay.addLayout(self.alerts)
        self.retry = None
        self.open_connections = None

        c = Card("Replacements")
        bar = QHBoxLayout()
        self.filter = QComboBox()
        for label, _ in FILTERS:
            self.filter.addItem(label)
        self.filter.currentIndexChanged.connect(self.reload)
        bar.addWidget(self.filter)
        bar.addStretch(1)
        c.lay.addLayout(bar)
        self.acts = QTableWidget(0, 6)
        self.acts.setHorizontalHeaderLabels(["#", "Item", "Status", "Since", "Why", "Note"])
        self._table(self.acts, stretch=(1, 4, 5))
        c.add(self.acts, 1)
        lay.addWidget(c, 3)

        c = Card("Quarantine")
        self.qinfo = QLabel("")
        self.qinfo.setObjectName("muted")
        c.add(self.qinfo)
        self.q = QTableWidget(0, 5)
        self.q.setHorizontalHeaderLabels(["#", "Item", "Quarantined", "Size", "Moved to"])
        self._table(self.q, stretch=(1, 4))
        c.add(self.q, 1)
        row = QHBoxLayout()
        b = QPushButton("Restore selected")
        b.clicked.connect(self.restore)
        o = QPushButton("Open quarantine folder")
        o.clicked.connect(self.open_q)
        row.addWidget(b)
        row.addWidget(o)
        row.addStretch(1)
        c.lay.addLayout(row)
        lay.addWidget(c, 2)

    @staticmethod
    def _table(t, stretch=()):
        t.verticalHeader().hide()
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setShowGrid(False)
        h = t.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeToContents)
        for i in stretch:
            h.setSectionResizeMode(i, QHeaderView.Stretch)

    def show_health(self, results: dict):
        from .. import health, settings as settings_mod
        while self.alerts.count():
            w = self.alerts.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        for r in health.failing(settings_mod.load(), results, arr_only=True):
            self.alerts.addWidget(alert_row(
                f"Replacements for {r['name']} can't go ahead: FrameMedic can't reach it ({r['problem']}). "
                f"{r['advice']}",
                [("Try again", lambda: self.retry and self.retry()),
                 ("Open Connections", lambda: self.open_connections and self.open_connections())]))

    def reload(self):
        con = self.get_con()
        st = FILTERS[self.filter.currentIndex()][1]
        sql = "SELECT * FROM actions"
        params = []
        if st:
            sql += f" WHERE status IN ({','.join('?' * len(st))})"
            params = list(st)
        rows = con.execute(sql + " ORDER BY id DESC LIMIT 2000", params).fetchall()
        self.acts.setRowCount(0)
        for a in rows:
            i = self.acts.rowCount()
            self.acts.insertRow(i)
            vals = [str(a["id"]), a["label"] or os.path.basename(a["path"] or ""), STATUS_TEXT.get(a["status"], a["status"]),
                    fmt_ts(a["created"]), (a["reason"] or "")[:200], a["note"] or ""]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setToolTip(v if j != 1 else (a["path"] or ""))
                self.acts.setItem(i, j, it)
        q = engine.quarantine_list(con)
        self.q.setRowCount(0)
        for x in q:
            i = self.q.rowCount()
            self.q.insertRow(i)
            for j, v in enumerate([str(x["id"]), x["label"] or os.path.basename(x["path"]), fmt_ts(x["created"]),
                                   human_size(x["size"]), x["quarantine_path"]]):
                it = QTableWidgetItem(v)
                it.setToolTip(v)
                self.q.setItem(i, j, it)
        self.qinfo.setText(f"{len(q)} files, {human_size(sum(x['size'] for x in q))}. "
                           "Restoring puts a file back where it was and asks Sonarr/Radarr to rescan it.")

    def restore(self):
        rows = {i.row() for i in self.q.selectionModel().selectedRows()}
        if not rows:
            return
        ids = [int(self.q.item(r, 0).text()) for r in rows]
        if not confirm(self, "Restore from quarantine",
                       f"Move {len(ids)} quarantined file(s) back to their original folder? If a replacement already "
                       "arrived, the restored copy is saved next to it with '.restored' in its name."):
            return
        con, ctx = self.get_con(), self.get_ctx()
        msgs = []
        for i in ids:
            try:
                msgs.append(engine.restore_action(con, ctx, i))
            except Exception as e:
                msgs.append(f"#{i}: {e}")
        info(self, "Restore", "\n\n".join(msgs))
        self.reload()
        self.changed.emit()

    def open_q(self):
        ctx = self.get_ctx()
        name = ctx.cfg["replace"]["quarantine_dirname"]
        for drive in sorted({os.path.splitdrive(r)[0] for r in ctx.cfg["general"]["roots"]}):
            p = os.path.join(drive + os.sep, name)
            if os.path.isdir(p):
                os.startfile(p)
                return
        info(self, "Quarantine", "The quarantine folder doesn't exist yet (nothing has been quarantined).")

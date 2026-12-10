from __future__ import annotations

import os
import subprocess

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import engine
from ..util import fmt_ts, human_size
from .widgets import Card, alert_row, confirm, error, info, page_header

STATUS_TEXT = {"pending": "Waiting for download", "in_progress": "Replacing",
               "replaced": "Downloaded, waiting for its check",
               "verified": "Done: new copy passed its check", "purged": "Done: quarantine cleared",
               "resolved": "Done: resolved", "superseded": "New copy was bad too; replaced again",
               "needs_attention": "Needs attention", "failed": "Failed", "restored": "Undone: restored by you",
               "rolled_back": "Undone: interrupted and rolled back",
               "held": "Held in quarantine (no Sonarr/Radarr)"}
FILTERS = [("Open (in progress + attention)", ("pending", "in_progress", "replaced", "needs_attention", "failed")),
           ("In progress", ("pending", "in_progress", "replaced")),
           ("Needs attention", ("needs_attention", "failed")),
           ("Held in quarantine", ("held",)),
           ("Completed", ("verified", "purged", "resolved")),
           ("Undone or replaced again", ("restored", "rolled_back", "superseded")),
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
            "Bad files go to quarantine, then Sonarr/Radarr download a new copy. Quarantine clears itself."))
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
        self.updated = QLabel("")
        self.updated.setObjectName("muted")
        bar.addWidget(self.updated)
        self.refresh_btn = QPushButton("\u21bb  Refresh")
        self.refresh_btn.setToolTip("Reload both lists now (they also update by themselves while a run is going)")
        self.refresh_btn.clicked.connect(self.reload)
        bar.addWidget(self.refresh_btn)
        c.lay.addLayout(bar)
        self.acts = QTableWidget(0, 6)
        self.acts.setHorizontalHeaderLabels(["#", "Item", "Status", "Since", "Why", "Note"])
        self._table(self.acts, "replacements")
        c.add(self.acts, 1)
        lay.addWidget(c, 3)

        c = Card("Quarantine")
        self.qinfo = QLabel("")
        self.qinfo.setObjectName("muted")
        c.add(self.qinfo)
        self.q = QTableWidget(0, 5)
        self.q.setHorizontalHeaderLabels(["#", "Item", "Quarantined", "Size", "Moved to"])
        self._table(self.q, "quarantine")
        c.add(self.q, 1)
        row = QHBoxLayout()
        b = QPushButton("Restore selected")
        b.clicked.connect(self.restore)
        o = QPushButton("Open quarantine folder")
        o.clicked.connect(self.open_q)
        dl = QPushButton("Deletion log")
        dl.setToolTip("Every file FrameMedic has permanently deleted, when, and why")
        dl.clicked.connect(self.open_deletions)
        row.addWidget(b)
        row.addWidget(o)
        row.addWidget(dl)
        row.addStretch(1)
        c.lay.addLayout(row)
        lay.addWidget(c, 2)

    @staticmethod
    def _table(t, key):
        from .tables import setup_table
        setup_table(t, key)

    def show_health(self, results: dict):
        from .. import health, settings as settings_mod
        while self.alerts.count():
            w = self.alerts.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        for r in health.failing(settings_mod.load(), results, arr_only=True):
            self.alerts.addWidget(alert_row(
                f"Replacements paused: can't reach {r['name']} ({r['problem']}). {r['advice']}",
                [("Try again", lambda: self.retry and self.retry()),
                 ("Open Connections", lambda: self.open_connections and self.open_connections())]))

    @staticmethod
    def _selected_ids(t) -> set[str]:
        return {t.item(i.row(), 0).text() for i in t.selectionModel().selectedRows() if t.item(i.row(), 0)}

    @staticmethod
    def _reselect(t, ids: set[str]):
        """Keep the same rows selected after a reload (a refresh mustn't lose what you picked)."""
        if not ids:
            return
        from PySide6.QtCore import QItemSelectionModel
        sm = t.selectionModel()
        for r in range(t.rowCount()):
            it = t.item(r, 0)
            if it and it.text() in ids:
                sm.select(t.model().index(r, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def reload(self):
        import datetime as dt
        keep_acts, keep_q = self._selected_ids(self.acts), self._selected_ids(self.q)
        try:
            self._reload()
        finally:
            self._reselect(self.acts, keep_acts)
            self._reselect(self.q, keep_q)
            self.updated.setText(f"Updated {dt.datetime.now():%H:%M:%S}")

    def _reload(self):
        con = self.get_con()
        st = FILTERS[self.filter.currentIndex()][1]
        sql = "SELECT * FROM actions"
        params = []
        if st:
            sql += f" WHERE status IN ({','.join('?' * len(st))})"
            params = list(st)
        rows = con.execute(sql + " ORDER BY id DESC LIMIT 2000", params).fetchall()
        self.acts.setRowCount(0)
        self.acts._column_widths.fit_soon()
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
        self.q._column_widths.fit_soon()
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

    def open_deletions(self):
        from .. import paths
        p = os.path.join(paths.log_dir(), "deletions.log")
        if not os.path.exists(p):
            info(self, "Deletion log", "FrameMedic hasn't permanently deleted anything.")
            return
        from .page_files import TextDialog
        with open(p, encoding="utf-8") as f:
            text = f.read()
        TextDialog(self, "Deletion log", text or "Empty.").exec()

    def open_q(self):
        ctx = self.get_ctx()
        for p in reversed(engine.quarantine_dirs(ctx.cfg)):     # the chosen folder first, if there is one
            if os.path.isdir(p):
                os.startfile(p)
                return
        info(self, "Quarantine", "The quarantine folder doesn't exist yet (nothing has been quarantined).")

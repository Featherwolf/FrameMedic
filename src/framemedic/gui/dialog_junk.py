"""Review junk and leftover files found in library folders. Nothing happens without a click."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .. import engine
from ..util import fmt_ts, human_size
from .widgets import confirm, info
from .shell import show_in_folder

KIND = {"dangerous": "Program / script / shortcut", "leftover": "Leftover download or archive"}


class JunkDialog(QDialog):
    def __init__(self, con, ctx, parent=None):
        super().__init__(parent)
        self.con, self.ctx = con, ctx
        self.setWindowTitle("Junk & leftover files")
        self.resize(980, 520)
        lay = QVBoxLayout(self)
        note = QLabel("Files in library folders that aren't media. Programs and shortcuts can hide malware; leftovers are "
                      "unfinished downloads. Moving to quarantine can be undone.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        lay.addWidget(note)
        self.t = QTableWidget(0, 4)
        self.t.setHorizontalHeaderLabels(["Kind", "File", "Size", "First seen"])
        from .tables import setup_table
        self.t_cw = setup_table(self.t, "junk", defaults={0: 190, 1: 520, 2: 90})
        lay.addWidget(self.t, 1)
        row = QHBoxLayout()
        for text, fn in (("Open folder", self.open_folder), ("Copy path", self.copy),
                         ("Move selected to quarantine", self.quarantine)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.load()

    def load(self):
        self.t.setRowCount(0)
        self.t_cw.fit_soon()
        for j in self.con.execute("SELECT * FROM junk ORDER BY kind, path"):
            if not os.path.exists(j["path"]) and os.environ.get("FRAMEMEDIC_DEMO") != "1":
                continue
            i = self.t.rowCount()
            self.t.insertRow(i)
            for c, v in enumerate((KIND.get(j["kind"], j["kind"]), j["path"], human_size(j["size"]),
                                   fmt_ts(j["first_seen"]))):
                it = QTableWidgetItem(v)
                it.setToolTip(v)
                it.setData(Qt.UserRole, j["path"])
                it.setData(Qt.UserRole + 1, (j["size"], j["mtime"], j["file_id"]))   # the file as it was listed
                self.t.setItem(i, c, it)

    def selected(self) -> list[str]:
        return [self.t.item(i.row(), 1).data(Qt.UserRole) for i in self.t.selectionModel().selectedRows()]

    def selected_listed(self) -> list[tuple]:
        """(path, (size, mtime) as listed) of each selected row."""
        return [(self.t.item(i.row(), 1).data(Qt.UserRole), self.t.item(i.row(), 1).data(Qt.UserRole + 1))
                for i in self.t.selectionModel().selectedRows()]

    def open_folder(self):
        sel = self.selected()
        if sel and os.path.exists(sel[0]):
            show_in_folder(sel[0])

    def copy(self):
        QGuiApplication.clipboard().setText("\n".join(self.selected()))

    def quarantine(self):
        sel = self.selected_listed()           # the files as they were listed, not as the table is now
        if not sel or not confirm(self, "Move to quarantine",
                                  f"Move {len(sel)} file(s) to the quarantine folder on the same drive?", "Move"):
            return
        done, errs = 0, []
        for p, listed in sel:
            try:
                engine.quarantine_junk(self.ctx.cfg, p, tuple(listed) if listed else None)
                self.con.execute("DELETE FROM junk WHERE path=?", (p,))
                done += 1
            except OSError as e:
                errs.append(f"{p}: {e}")
        self.con.commit()
        self.load()
        info(self, "Quarantine", f"Moved {done} file(s)." + ("\n\n" + "\n".join(errs) if errs else ""))

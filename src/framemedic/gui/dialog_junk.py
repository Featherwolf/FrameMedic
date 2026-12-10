"""Review junk and leftover files found in library folders. Nothing happens without a click."""
from __future__ import annotations

import os
import subprocess

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from .. import engine
from ..util import fmt_ts, human_size
from .widgets import confirm, info

KIND = {"dangerous": "Program / script / shortcut", "leftover": "Leftover download or archive"}


class JunkDialog(QDialog):
    def __init__(self, con, ctx, parent=None):
        super().__init__(parent)
        self.con, self.ctx = con, ctx
        self.setWindowTitle("Junk & leftover files")
        self.resize(980, 520)
        lay = QVBoxLayout(self)
        note = QLabel("Files in your library folders that aren't media. Programs, scripts and shortcuts don't belong "
                      "there and are a common way malware hides in downloads. Leftovers are partial downloads and "
                      "archives that were never cleaned up. Moving to quarantine is reversible: each file gets a note "
                      "of where it came from. The list refreshes on the next run.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        lay.addWidget(note)
        self.t = QTableWidget(0, 4)
        self.t.setHorizontalHeaderLabels(["Kind", "File", "Size", "First seen"])
        self.t.verticalHeader().hide()
        self.t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.t.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.t.setShowGrid(False)
        h = self.t.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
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
                self.t.setItem(i, c, it)

    def selected(self) -> list[str]:
        return [self.t.item(i.row(), 1).data(Qt.UserRole) for i in self.t.selectionModel().selectedRows()]

    def open_folder(self):
        sel = self.selected()
        if sel and os.path.exists(sel[0]):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(sel[0])])

    def copy(self):
        QGuiApplication.clipboard().setText("\n".join(self.selected()))

    def quarantine(self):
        sel = self.selected()
        if not sel or not confirm(self, "Move to quarantine",
                                  f"Move {len(sel)} file(s) to the quarantine folder on the same drive?", "Move"):
            return
        done, errs = 0, []
        for p in sel:
            try:
                engine.quarantine_junk(self.ctx.cfg, p)
                self.con.execute("DELETE FROM junk WHERE path=?", (p,))
                done += 1
            except OSError as e:
                errs.append(f"{p}: {e}")
        self.con.commit()
        self.load()
        info(self, "Quarantine", f"Moved {done} file(s)." + ("\n\n" + "\n".join(errs) if errs else ""))

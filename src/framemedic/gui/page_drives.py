from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .. import proc, settings as settings_mod, smart
from ..util import fmt_ts
from . import theme
from .widgets import Card, banner, page_header
from .worker import run_job

COLOR = {"healthy": "ok", "warning": "suspect", "failing": "corrupt", "unknown": "pending"}


class DrivesPage(QWidget):
    def __init__(self, get_con, parent=None):
        super().__init__(parent)
        self.get_con = get_con
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 16)
        lay.setSpacing(10)
        lay.addWidget(page_header(
            "Drive health",
            "Checked each run. Full SMART data needs smartctl and admin rights; a failing disk pauses replacements."))
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setObjectName("muted")
        lay.addWidget(self.note)
        c = Card("Disks")
        self.t = QTableWidget(0, 5)
        self.t.setHorizontalHeaderLabels(["Status", "Disk", "Model", "Serial", "Detail"])
        from .tables import setup_table
        self.t_cw = setup_table(self.t, "drives")
        c.add(self.t, 1)
        row = QHBoxLayout()
        self.btn = QPushButton("Check now")
        self.btn.setObjectName("primary")
        self.btn.clicked.connect(self.check_now)
        self.when = QLabel("")
        self.when.setObjectName("muted")
        row.addWidget(self.btn)
        row.addWidget(self.when, 1)
        c.lay.addLayout(row)
        lay.addWidget(c, 1)

    def reload(self):
        tools = proc.find_tools(settings_mod.load()["tools"])
        self.note.setText(("smartctl found: " + tools["smartctl"] + " (needs the app to run as administrator "
                           "for full data).") if tools["smartctl"] else
                          "smartctl not found. Install smartmontools (free, from smartmontools.org) for full SMART "
                          "data; Windows' basic health status is used meanwhile.")
        rows = smart.latest(self.get_con())
        self.t.setRowCount(0)
        self.t_cw.fit_soon()
        for d in rows:
            i = self.t.rowCount()
            self.t.insertRow(i)
            st = QTableWidgetItem("  " + d["status"])
            st.setData(Qt.DecorationRole, QColor(theme.current["status"][COLOR.get(d["status"], "pending")]))
            self.t.setItem(i, 0, st)
            for j, v in enumerate((d["disk"], d["model"], d["serial"], d["detail"]), start=1):
                it = QTableWidgetItem(v or "")
                it.setToolTip(v or "")
                self.t.setItem(i, j, it)
        self.when.setText(f"Last checked {fmt_ts(rows[0]['at'])}" if rows else "Not checked yet")

    def check_now(self):
        self.btn.setEnabled(False)
        self.btn.setText("Checking...")
        tools = proc.find_tools(settings_mod.load()["tools"])

        def work():
            from .. import store
            con = store.connect()
            try:
                return smart.check_and_record(con, tools["smartctl"])[1]     # the same check as each run: saved?
            finally:
                con.close()

        def done(saved=True):
            self.btn.setEnabled(True)
            self.btn.setText("Check now")
            self.reload()
            if saved is False:
                self.when.setText(self.when.text() + " (the new check couldn't be saved; see the activity log)")

        run_job(self, work, key="smart", on_done=done, on_fail=lambda e: (done(), self.when.setText(f"Check failed: {e}")))

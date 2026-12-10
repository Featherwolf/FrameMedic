from __future__ import annotations

import json
import os
import subprocess

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMenu, QPlainTextEdit, QPushButton, QTableView, QVBoxLayout, QWidget,
                               QDialog, QDialogButtonBox)

from .. import engine, reports, store
from ..util import fmt_ts, human_size, key_of
from . import theme
from .widgets import page_header, confirm, error

FILTERS = [("Flagged (corrupt + suspect)", ("corrupt", "suspect")), ("Corrupt", ("corrupt",)),
           ("Suspect", ("suspect",)), ("Ignored", ("ignored",)), ("Quick-checked only", ("pending",)),
           ("OK", ("ok",)), ("Not checked yet", (None,)), ("Everything", None)]
COLS = ["Verdict", "File", "Size", "Modified", "Last checked", "Problem"]


class FilesModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows: list[dict] = []

    def rowCount(self, parent=QModelIndex()):
        return len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(COLS)

    def headerData(self, s, o, role=Qt.DisplayRole):
        if o == Qt.Horizontal and role == Qt.DisplayRole:
            return COLS[s]
        return None

    def data(self, idx, role=Qt.DisplayRole):
        r = self.rows[idx.row()]
        c = idx.column()
        v = r["verdict"] or "unchecked"
        if role == Qt.DisplayRole:
            return [reports.VERDICT_LABEL.get(v, v), r["path"], human_size(r["size"]), fmt_ts(r["mtime"]),
                    fmt_ts(r["checked"]), r["problem"]][c]
        if role == Qt.ToolTipRole and c in (1, 5):
            return r["path"] if c == 1 else r["problem"]
        if role == Qt.DecorationRole and c == 0:
            return QColor(theme.current["status"].get(v, theme.current["status"]["pending"]))
        if role == Qt.TextAlignmentRole and c == 2:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.UserRole:
            return r
        return None

    def sort(self, column, order=Qt.AscendingOrder):
        keyf = [lambda r: r["verdict"] or "", lambda r: r["path"].lower(), lambda r: r["size"] or 0,
                lambda r: r["mtime"] or 0, lambda r: r["checked"] or 0, lambda r: r["problem"]][column]
        self.layoutAboutToBeChanged.emit()
        self.rows.sort(key=keyf, reverse=(order == Qt.DescendingOrder))
        self.layoutChanged.emit()

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


class FilesPage(QWidget):
    changed = Signal()

    def __init__(self, get_con, get_ctx, parent=None):
        super().__init__(parent)
        self.get_con, self.get_ctx = get_con, get_ctx
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 16)
        lay.setSpacing(10)
        lay.addWidget(page_header("Files", "Every library file and its latest result. Right-click a file for actions."))
        bar = QHBoxLayout()
        self.filter = QComboBox()
        for label, _ in FILTERS:
            self.filter.addItem(label)
        self.filter.currentIndexChanged.connect(self.reload)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search path or problem")
        self.search.setClearButtonEnabled(True)
        self._t = QTimer(self, singleShot=True, interval=300, timeout=self.reload)
        self.search.textChanged.connect(lambda: self._t.start())
        self.count = QLabel("")
        self.count.setObjectName("muted")
        check = QPushButton("Check a file...")
        check.clicked.connect(self.check_file_dialog)
        bar.addWidget(self.filter)
        bar.addWidget(self.search, 1)
        bar.addWidget(self.count)
        bar.addWidget(check)
        lay.addLayout(bar)

        self.model = FilesModel()
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setSortingEnabled(True)
        self.view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.view.verticalHeader().hide()
        self.view.setShowGrid(False)
        self.view.setWordWrap(False)
        self.view.setAlternatingRowColors(False)
        h = self.view.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.Interactive)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        for i, w in ((0, 120), (2, 80), (3, 120), (4, 120), (5, 360)):
            self.view.setColumnWidth(i, w)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.menu)
        self.view.doubleClicked.connect(lambda i: self.show_details(self.model.rows[i.row()]))
        lay.addWidget(self.view, 1)

        acts = QHBoxLayout()
        for text, fn in (("Details", lambda: self.selected() and self.show_details(self.selected()[0])),
                         ("Check again next run", self.recheck), ("Mark as fine (ignore)", lambda: self.mark("ignore")),
                         ("Replace on next run", lambda: self.mark("replace")), ("Clear mark", lambda: self.mark(None)),
                         ("Open folder", self.open_folder)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            acts.addWidget(b)
        acts.addStretch(1)
        lay.addLayout(acts)

    def selected(self) -> list[dict]:
        return [self.model.rows[i.row()] for i in self.view.selectionModel().selectedRows()]

    def reload(self):
        con = self.get_con()
        verdicts = FILTERS[self.filter.currentIndex()][1]
        where, params = [], []
        if verdicts is not None:
            if verdicts == (None,):
                where.append("verdict IS NULL")
            else:
                where.append(f"verdict IN ({','.join('?' * len(verdicts))})")
                params += list(verdicts)
        q = self.search.text().strip()
        if q:
            where.append("(path LIKE ? OR probe_detail LIKE ? OR deep_detail LIKE ? OR plex_flag LIKE ?)")
            params += [f"%{q}%"] * 4
        sql = "SELECT * FROM files" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY mtime DESC LIMIT 50000"
        rows = []
        for r in con.execute(sql, params):
            rows.append({"pkey": r["pkey"], "verdict": r["verdict"], "path": r["path"], "size": r["size"],
                         "mtime": r["mtime"], "checked": r["deep_at"] or r["probe_at"], "problem": reports.problem_text(r),
                         "override": r["user_override"]})
        self.model.set_rows(rows)
        self.count.setText(f"{len(rows):,} files" + (" (first 50,000)" if len(rows) >= 50000 else ""))

    def menu(self, pos):
        if not self.selected():
            return
        m = QMenu(self)
        m.addAction("Details", lambda: self.show_details(self.selected()[0]))
        m.addAction("Copy path", lambda: QGuiApplication.clipboard().setText("\n".join(r["path"] for r in self.selected())))
        m.addAction("Open folder", self.open_folder)
        m.addSeparator()
        m.addAction("Check again next run", self.recheck)
        m.addAction("Check now", lambda: self.check_now(self.selected()[0]["path"]))
        m.addSeparator()
        m.addAction("Mark as fine (ignore)", lambda: self.mark("ignore"))
        m.addAction("Replace on next run", lambda: self.mark("replace"))
        m.addAction("Clear mark", lambda: self.mark(None))
        m.exec(self.view.viewport().mapToGlobal(pos))

    def mark(self, value):
        rows = self.selected()
        if not rows:
            return
        if value == "replace" and not confirm(
                self, "Replace files", f"Mark {len(rows)} file(s) for replacement? They'll be replaced on the next "
                                       "run in Auto-replace mode (quarantined first), within the per-run limit."):
            return
        con = self.get_con()
        for r in rows:
            store.set_override(con, r["pkey"], value)
        self.reload()
        self.changed.emit()

    def recheck(self):
        rows = self.selected()
        if not rows:
            return
        con = self.get_con()
        q = ",".join("?" * len(rows))
        store.reset_checks(con, f"pkey IN ({q})", [r["pkey"] for r in rows])
        self.reload()
        self.changed.emit()

    def open_folder(self):
        rows = self.selected()
        if rows:
            p = rows[0]["path"]
            if os.path.exists(p):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
            elif os.path.isdir(os.path.dirname(p)):
                os.startfile(os.path.dirname(p))

    def show_details(self, row):
        con = self.get_con()
        r = con.execute("SELECT * FROM files WHERE pkey=?", (row["pkey"],)).fetchone()
        if not r:
            return
        info = json.loads(r["info"] or "{}")
        lines = [r["path"], "",
                 f"Verdict: {reports.VERDICT_LABEL.get(r['verdict'] or 'unchecked')}",
                 f"Size: {human_size(r['size'])}   Modified: {fmt_ts(r['mtime'])}",
                 f"Container: {info.get('container', '-')}   Video: {', '.join(info.get('video', [])) or '-'}",
                 f"Audio: {', '.join(info.get('audio', [])) or '-'}   Duration: {(r['duration'] or 0) / 60:.1f} min", "",
                 f"Quick check ({fmt_ts(r['probe_at'])}): {r['probe_status'] or 'not yet'} {r['probe_detail'] or ''}",
                 f"Deep check ({fmt_ts(r['deep_at'])}): {r['deep_status'] or 'not yet'} {r['deep_detail'] or ''}",
                 f"Plex: {r['plex_flag'] or 'no problem reported'}",
                 f"Your mark: {r['user_override'] or '-'}"]
        acts = con.execute("SELECT * FROM actions WHERE pkey=? ORDER BY id", (r["pkey"],)).fetchall()
        for a in acts:
            lines.append(f"Replacement #{a['id']}: {a['status']} ({fmt_ts(a['created'])}) {a['note'] or ''}")
        TextDialog(self, "File details", "\n".join(lines)).exec()

    def check_file_dialog(self):
        p, _ = QFileDialog.getOpenFileName(self, "Check a video file", "",
                                           "Video files (*.mkv *.mp4 *.m4v *.avi *.ts *.m2ts *.mov *.wmv *.mpg *.mpeg *.webm *.flv);;All files (*)")
        if p:
            self.check_now(p)

    def check_now(self, path):
        from .worker import run_job
        dlg = TextDialog(self, "Checking...", f"Checking {path}\n\nThis can take up to a minute for large files.")
        dlg.show()

        def done(res):
            p, d = res.get("probe", {}), res.get("deep")
            verdict = "corrupt" if "corrupt" in (p.get("status"), (d or {}).get("status")) else \
                      ("suspect" if "suspect" in (p.get("status"), (d or {}).get("status")) else "ok")
            dlg.set_text(f"{path}\n\nResult: {verdict.upper()}\n\nQuick check: {p.get('status')} {p.get('detail', '')}\n"
                         f"Deep check: {(d or {}).get('status', 'skipped')} {(d or {}).get('detail', '')}")
            dlg.setWindowTitle("Check result")

        run_job(self, lambda: engine.check_one(self.get_ctx(), path), on_done=done,
                on_fail=lambda e: dlg.set_text(f"{path}\n\nCheck failed: {e}"))


class TextDialog(QDialog):
    def __init__(self, parent, title, text):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(720, 360)
        lay = QVBoxLayout(self)
        self.t = QPlainTextEdit(text)
        self.t.setReadOnly(True)
        lay.addWidget(self.t)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        lay.addWidget(bb)

    def set_text(self, text):
        self.t.setPlainText(text)

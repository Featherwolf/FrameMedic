from __future__ import annotations

import json
import os

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton, QTableView, QVBoxLayout,
                               QWidget, QDialog, QDialogButtonBox)

from .. import engine, reports, settings as settings_mod, store
from ..util import fmt_ts, human_size, key_of
from . import theme
from .widgets import page_header, confirm, error, info
from .shell import open_path, show_in_folder

FILTERS = [("Flagged (corrupt + suspect)", ("corrupt", "suspect")), ("Corrupt", ("corrupt",)),
           ("Suspect", ("suspect",)), ("Ignored", ("ignored",)), ("Quick-checked only", ("pending",)),
           ("OK", ("ok",)), ("Not checked yet", (None,)), ("Everything", None)]
COLS = ["", "Verdict", "Scheduled", "Replaced by", "File", "Size", "Modified", "Last checked", "Problem"]
WHERE = [("All folders", None), ("Sonarr/Radarr folders (replaced)", ("arr",)),
         ("Other folders (reported only)", ("scan", "none", "nokey", "overlap", "held"))]


def scheduled_text(r: dict) -> str:
    """What's lined up for this file, so it's clear a request was taken (and isn't made twice)."""
    a = r.get("action")
    if a:
        if a == "imported_pause" and r.get("override") == "replace":
            return "Replace queued"                  # (you asked: the imported pause doesn't hold it back)
        return {"pending": "Replacing", "replaced": "Checking new copy", "in_progress": "Replacing",
                "needs_attention": "Needs attention", "failed": "Replace failed",
                "imported_pause": "Paused (imported history)"}.get(a, "Replacing")
    if r.get("queued") == "recheck":
        return "Check queued"
    if r.get("queued") == "rechecking":
        return "Being checked"
    if r.get("override") == "replace":
        return "Replace queued"
    if r.get("override") == "ignore":
        return "Marked fine"
    if r.get("restored"):
        return "Restored by you"
    return ""


SCHEDULED_TIP = {"Check queued": "Will be checked again at the start of the next run",
                 "Being checked": "Being checked again in the current run",
                 "Replace queued": "Will be replaced on the next run (Auto-replace mode)",
                 "Replacing": "Sonarr/Radarr are getting a new copy",
                 "Checking new copy": "The new copy arrived; it's checked on the next run",
                 "Marked fine": "You marked this file as fine; it won't be replaced",
                 "Restored by you": "You restored this file from quarantine, so it's left alone unless you mark it: "
                                    "Replace on next run",
                 "Paused (imported history)": "An imported database lists an unfinished replacement of this file, so "
                                              "it isn't replaced automatically. Replace on next run goes ahead."}


class FilesModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows: list[dict] = []
        self.checked: set[str] = set()      # pkeys ticked in the first column (kept across reloads)

    def rowCount(self, parent=QModelIndex()):
        return len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return len(COLS)

    def headerData(self, s, o, role=Qt.DisplayRole):
        if o == Qt.Horizontal and role == Qt.DisplayRole:
            return COLS[s]
        if o == Qt.Horizontal and role == Qt.ToolTipRole and s == 0:
            return "Tick files to act on several at once"
        if o == Qt.Horizontal and role == Qt.ToolTipRole and s == 3:
            return "Who gets a new copy of a broken file: its folder's Sonarr/Radarr, or nobody (reported only)"
        return None

    def flags(self, idx):
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        return f | Qt.ItemIsUserCheckable if idx.column() == 0 else f

    def setData(self, idx, value, role=Qt.EditRole):
        if role == Qt.CheckStateRole and idx.column() == 0:
            k = self.rows[idx.row()]["pkey"]
            if Qt.CheckState(value) == Qt.Checked:
                self.checked.add(k)
            else:
                self.checked.discard(k)
            self.dataChanged.emit(idx, idx, [Qt.CheckStateRole])
            self.on_checked()
            return True
        return False

    def on_checked(self):
        """Set by the page: called when ticks change."""

    def set_all(self, on: bool):
        self.checked = {r["pkey"] for r in self.rows} if on else set()
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, 0), [Qt.CheckStateRole])
        self.on_checked()

    def data(self, idx, role=Qt.DisplayRole):
        r = self.rows[idx.row()]
        c = idx.column()
        v = r["verdict"] or "unchecked"
        if role == Qt.CheckStateRole and c == 0:
            return Qt.Checked if r["pkey"] in self.checked else Qt.Unchecked
        if role == Qt.DisplayRole:
            return ["", reports.VERDICT_LABEL.get(v, v), scheduled_text(r), r["by"], r["path"], human_size(r["size"]),
                    fmt_ts(r["mtime"]), fmt_ts(r["checked"]), r["problem"]][c]
        if role == Qt.ToolTipRole and c in (2, 3, 4, 8):
            return {2: SCHEDULED_TIP.get(scheduled_text(r), ""), 3: settings_mod.REPLACED_TIP.get(r["by_kind"], ""),
                    4: r["path"], 8: r["problem"]}[c]
        if role == Qt.ForegroundRole and c == 3 and r["by_kind"] != "arr":
            return QColor(theme.current["ink2"])
        if role == Qt.DecorationRole and c == 1:
            return QColor(theme.current["status"].get(v, theme.current["status"]["pending"]))
        if role == Qt.ForegroundRole and c == 2 and scheduled_text(r):
            return QColor(theme.current["accent"])
        if role == Qt.TextAlignmentRole and c == 5:
            return int(Qt.AlignRight | Qt.AlignVCenter)
        if role == Qt.UserRole:
            return r
        return None

    def sort(self, column, order=Qt.AscendingOrder):
        keyf = [lambda r: r["pkey"] in self.checked, lambda r: r["verdict"] or "", scheduled_text,
                lambda r: r["by"].lower(), lambda r: r["path"].lower(), lambda r: r["size"] or 0, lambda r: r["mtime"] or 0,
                lambda r: r["checked"] or 0, lambda r: r["problem"]][column]
        self.layoutAboutToBeChanged.emit()
        # the highlighted rows follow their files: Qt remembers them by row number, so without this a sort moved
        # the highlight (and whatever is done with it, such as Replace on next run) to other files
        kept = self.persistentIndexList()
        keys = [self.rows[i.row()]["pkey"] for i in kept]
        self.rows.sort(key=keyf, reverse=(order == Qt.DescendingOrder))
        if kept:
            at = {r["pkey"]: n for n, r in enumerate(self.rows)}
            self.changePersistentIndexList(kept, [self.index(at[k], i.column()) for k, i in zip(keys, kept)])
        self.layoutChanged.emit()

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.checked &= {r["pkey"] for r in rows}        # ticks survive a reload, for files still listed
        self.endResetModel()
        self.on_checked()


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
        self.where = QComboBox()
        for label, _ in WHERE:
            self.where.addItem(label)
        self.where.setToolTip("Files in folders Sonarr/Radarr replace from, or in folders where broken files are "
                              "only reported")
        self.where.currentIndexChanged.connect(self.reload)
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
        bar.addWidget(self.where)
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
        self.view.setAlternatingRowColors(False)
        from .tables import setup_table
        setup_table(self.view, "files_v2", defaults={0: 34, 1: 100, 2: 125, 3: 130, 4: 320, 5: 80, 6: 120, 7: 120})
        self.view.horizontalHeader().setSortIndicator(6, Qt.DescendingOrder)     # the list comes newest first
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.menu)
        self.view.doubleClicked.connect(lambda i: i.column() > 0 and self.show_details(self.model.rows[i.row()]))
        self.model.on_checked = self.update_actions
        self.view.selectionModel().selectionChanged.connect(lambda *_: self.update_actions())
        lay.addWidget(self.view, 1)

        acts = QHBoxLayout()
        acts.setSpacing(6)
        self.all_box = QCheckBox("Select all")
        self.all_box.setToolTip("Tick every file shown")
        self.all_box.clicked.connect(lambda on: self.model.set_all(on))
        acts.addWidget(self.all_box)
        self.sel_label = QLabel("")
        self.sel_label.setObjectName("muted")
        self.sel_label.setMinimumWidth(80)
        acts.addWidget(self.sel_label)
        self.btns = {}
        for key, text, fn in (("details", "Details", lambda: self.selected() and self.show_details(self.selected()[0])),
                              ("recheck", "Check again next run", self.recheck),
                              ("ignore", "Mark as fine", lambda: self.mark("ignore")),
                              ("replace", "Replace on next run", lambda: self.mark("replace")),
                              ("clear", "Clear mark", lambda: self.mark(None)),
                              ("folder", "Open folder", self.open_folder)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            acts.addWidget(b)
            self.btns[key] = b
        acts.addStretch(1)
        lay.addLayout(acts)
        self.note = QLabel("")
        self.note.setObjectName("muted")
        lay.addWidget(self.note)
        self.update_actions()

    def selected(self) -> list[dict]:
        """The ticked files, or the highlighted rows when nothing is ticked."""
        if self.model.checked:
            return [r for r in self.model.rows if r["pkey"] in self.model.checked]
        return [self.model.rows[i.row()] for i in self.view.selectionModel().selectedRows()]

    def update_actions(self):
        """Buttons only offer what would change something, so the same request can't be made twice."""
        rows = self.selected()
        n = len(rows)
        ticked = len(self.model.checked)
        self.sel_label.setText(f"{ticked:,} ticked" if ticked else (f"{n} selected" if n else ""))
        self.all_box.setChecked(bool(self.model.rows) and ticked == len(self.model.rows))
        busy = lambda r: r.get("action") in ("pending", "in_progress", "replaced")
        can = {
            "details": n >= 1, "folder": n >= 1,
            "recheck": any(r.get("queued") not in ("recheck", "rechecking") and not busy(r) for r in rows),
            "replace": any(r.get("override") != "replace" and not busy(r) for r in rows),
            "ignore": any(r.get("override") != "ignore" for r in rows),
            "clear": any(r.get("override") or r.get("queued") == "recheck" for r in rows),
        }
        for k, b in self.btns.items():
            b.setEnabled(can[k])
        self.btns["recheck"].setToolTip("" if can["recheck"] or not n else "Already queued for the next run")
        self.btns["replace"].setToolTip("" if can["replace"] or not n else "Already queued or being replaced")

    def show_view(self, view: str, load: bool = True):
        """Show the files a notice is about: "bitrot" (silent corruption), "corrupt", or "search:<text>" (flagged
        files whose path or problem contains it)."""
        names = [n for n, _ in FILTERS]
        if view == "corrupt":
            idx, text = names.index("Corrupt"), ""
        elif view == "bitrot":
            idx, text = names.index("Everything"), "silent corruption (bitrot)"     # (the checksum note's words)
        elif view.startswith("search:"):
            idx, text = names.index("Flagged (corrupt + suspect)"), view[len("search:"):]
        else:
            return
        self.filter.blockSignals(True)
        self.filter.setCurrentIndex(idx)
        self.filter.blockSignals(False)
        self.search.blockSignals(True)
        self.search.setText(text)
        self.search.blockSignals(False)
        if load:
            self.reload()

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
            where.append("(path LIKE ? OR probe_detail LIKE ? OR deep_detail LIKE ? OR plex_flag LIKE ? "
                         "OR hash_detail LIKE ? OR hash_error LIKE ?)")
            params += [f"%{q}%"] * 6
        sql = f"SELECT *, {store.RESTORED_SQL} AS restored FROM files" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY mtime DESC LIMIT 50000"
        open_acts = {a["pkey"]: ("imported_pause" if a["imported"] and a["status"] == "needs_attention"
                                 else a["status"]) for a in con.execute(
            "SELECT pkey, status, imported FROM actions WHERE status IN ('pending','in_progress','replaced',"
            "'needs_attention') ORDER BY imported IS NULL, id")}     # (this PC's own last: they win)
        try:
            ctx = self.get_ctx()
            usable = None if os.environ.get("FRAMEMEDIC_DEMO") == "1" else set(getattr(ctx, "arrs", {}) or {})
            fs = settings_mod.cached_folder_status(ctx.settings, usable)   # (never the disk: worked out elsewhere)
        except Exception:                                    # noqa: BLE001 - (no settings yet: nothing to label)
            fs = None
        try:
            auto = settings_mod.load().get("mode") == "replace"
        except Exception:                                    # noqa: BLE001
            auto = True
        kinds = WHERE[self.where.currentIndex()][1]
        rows = []
        for r in con.execute(sql, params):
            if fs is None:
                by, kind = settings_mod.CHECKING
            elif r["verdict"] in ("corrupt", "suspect"):     # (a flagged file: exactly as when acting, junctions too)
                by, kind = fs["files"].get(r["pkey"], settings_mod.CHECKING)
            else:
                by, kind = fs["roots"].get(os.path.normcase(os.path.normpath(r["root"])), ("", "none")) \
                    if r["root"] else ("", "none")
            if kinds is not None and kind not in kinds:
                continue
            if kind == "arr" and not auto:
                by += " (Auto-replace off)"
            rows.append({"pkey": r["pkey"], "verdict": r["verdict"], "path": r["path"], "size": r["size"],
                         "mtime": r["mtime"], "checked": r["deep_at"] or r["probe_at"], "problem": reports.problem_text(r),
                         "override": r["user_override"], "queued": r["queued"], "action": open_acts.get(r["pkey"]),
                         "by": by, "by_kind": kind, "restored": r["restored"]})
        self.model.set_rows(rows)
        self.count.setText(f"{len(rows):,} files" + (" (first 50,000)" if len(rows) >= 50000 else ""))

    def menu(self, pos):
        if not self.selected():
            return
        self.update_actions()
        m = QMenu(self)
        m.addAction("Details", lambda: self.show_details(self.selected()[0]))
        m.addAction("Copy path", lambda: QGuiApplication.clipboard().setText("\n".join(r["path"] for r in self.selected())))
        m.addAction("Open folder", self.open_folder)
        arr = m.addAction("Open in Sonarr/Radarr", lambda: self.open_in_arr(self.selected()[0]["path"]))
        arr.setEnabled(len(self.selected()) == 1)
        m.addSeparator()
        m.addAction("Check again next run", self.recheck).setEnabled(self.btns["recheck"].isEnabled())
        now = m.addAction("Check now", lambda: self.check_now(self.selected()[0]["path"]))
        now.setEnabled(len(self.selected()) == 1 and "check-now" not in (getattr(self, "_job_keys", None) or set()))
        m.addSeparator()
        m.addAction("Mark as fine", lambda: self.mark("ignore")).setEnabled(self.btns["ignore"].isEnabled())
        m.addAction("Replace on next run", lambda: self.mark("replace")).setEnabled(self.btns["replace"].isEnabled())
        m.addAction("Clear mark", lambda: self.mark(None)).setEnabled(self.btns["clear"].isEnabled())
        m.exec(self.view.viewport().mapToGlobal(pos))

    def mark(self, value):
        rows = self.selected()
        if not rows:
            return
        busy = lambda r: r.get("action") in ("pending", "in_progress", "replaced")
        if value == "replace":
            todo = [r for r in rows if r.get("override") != "replace" and not busy(r)]
        elif value == "ignore":
            todo = [r for r in rows if r.get("override") != "ignore"]
        else:
            todo = [r for r in rows if r.get("override") or r.get("queued") == "recheck"]
        skipped = len(rows) - len(todo)
        if not todo:
            self.note.setText("Nothing to change: " + ("already queued." if value else "nothing was marked."))
            return
        blk = settings_mod.load()["arr"].get("blocklist_first", True)
        if value == "replace" and not confirm(
                self, "Replace files", f"Replace {len(todo)} file(s) on the next run? (Auto-replace mode, within the "
                                       "per-run limit; each is quarantined first" +
                                       ("; the download it came from is blocklisted when it's clearly the one"
                                        if blk else "") + ".)",
                "Queue replacement"):
            return
        con, changed = self.get_con(), 0
        for r in todo:                           # (a mark is for the file that was shown, not for a new one at its path)
            saved = store.set_override(con, r["pkey"], value, (r["size"], r["mtime"]) if value else None)
            changed += bool(value) and saved is None
        if value is None:
            store.cancel_queued(con, [r["pkey"] for r in todo])
        what = {"replace": "queued for replacement on the next run", "ignore": "marked as fine",
                None: "cleared"}[value]
        self.note.setText(f"{len(todo) - changed} file(s) {what}." + (
            f" {skipped} already were." if skipped and value else "") + (
            f" {changed} changed since this list was loaded, so {'it was' if changed == 1 else 'they were'} left alone."
            if changed else ""))
        self.model.checked.clear()
        self.reload()
        self.changed.emit()

    def recheck(self):
        rows = self.selected()
        if not rows:
            return
        busy = [r for r in rows if r.get("action") in ("pending", "in_progress", "replaced")]
        queued, already = store.queue_recheck(self.get_con(), [r["pkey"] for r in rows if r not in busy])
        msg = f"{queued} file(s) queued to be checked again at the start of the next run" if queued else \
            "Nothing new to queue"
        extra = [f"{already} already queued"] if already else []
        if busy:
            extra.append(f"{len(busy)} being replaced")
        self.note.setText(msg + (f" ({', '.join(extra)})." if extra else "."))
        self.model.checked.clear()
        self.reload()
        self.changed.emit()

    def open_folder(self):
        rows = self.selected()
        if rows:
            p = rows[0]["path"]
            if os.path.exists(p):
                show_in_folder(p)
            elif os.path.isdir(os.path.dirname(p)):
                open_path(os.path.dirname(p))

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
                 *reports.whole_file_lines(r),
                 f"Plex: {r['plex_flag'] or 'no problem reported'}",
                 *([r["tdarr_note"] + "."] if r["tdarr_note"] else []),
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

    def open_in_arr(self, path):
        """The series' or movie's page in Sonarr/Radarr, looked up in the background."""
        from . import shell
        from .worker import run_job
        ctx = self.get_ctx()

        def done(r):
            if isinstance(r, tuple):
                shell.open_url(r[1])
            else:
                info(self, "Open in Sonarr/Radarr", f"Can't open it: {r}.")
        run_job(self, lambda: engine.arr_page(ctx, path=path), key="arr-page", on_done=done,
                on_fail=lambda e: info(self, "Open in Sonarr/Radarr", "Can't open it: Sonarr/Radarr couldn't be asked."))

    def check_now(self, path):
        from .worker import run_job
        if getattr(self, "_job_keys", None) and "check-now" in self._job_keys:
            info(self, "Check a file", "A file is being checked already. Wait for its result, then try again.")
            return
        if engine.run_active():
            info(self, "Check a file", "A scan is running, so this check would compete with it for the disks. "
                                      "Use 'Check again next run' instead, or try again when the scan is done.")
            return
        dlg = TextDialog(self, "Checking...", f"Checking {path}\n\nThis can take a few minutes for a large file.")
        dlg.show()

        def done(res):
            p, d = res.get("probe", {}), res.get("deep")
            found = (p.get("status"), (d or {}).get("status"))
            verdict = next((text for st, text in (("corrupt", "CORRUPT"), ("error", "COULDN'T BE CHECKED"),
                                                  ("suspect", "SUSPECT")) if st in found), "OK")
            dlg.set_text(f"{path}\n\nResult: {verdict}\n\nQuick check: {p.get('status')} {p.get('detail', '')}\n"
                         f"Deep check: {(d or {}).get('status', 'skipped')} {(d or {}).get('detail', '')}")
            dlg.setWindowTitle("Check result")

        run_job(self, lambda: engine.check_one(self.get_ctx(), path), key="check-now", on_done=done,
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

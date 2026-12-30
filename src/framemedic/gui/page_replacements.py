from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import engine
from ..util import fmt_ts, human_size
from .widgets import Card, alert_row, choose, confirm, error, info, page_header, plain_tip
from .shell import open_path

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


Q_COLS = ["", "#", "Item", "Replacement", "Deleted", "Quarantined", "Size", "Moved to"]
REPLACEMENT_STATE = {"pending": "not downloaded yet", "replaced": "downloaded, waiting for its check",
                     "verified": "checked OK", "superseded": "was bad too", "needs_attention": "needs attention",
                     "held": "none (held)", "failed": "failed"}


IMPORTED_PAUSE = ("From an imported database: this file isn't replaced automatically while this is unfinished. "
                  "Files > Replace on next run goes ahead.")


def _get(a, k):
    return a[k] if k in (a.keys() if hasattr(a, "keys") else a) else None


def wait_shown(a) -> bool:
    """Its wait reason is this database's own, belongs to its status (WAIT_STATUSES) and isn't overtaken by
    your Ready to delete."""
    from ..reports import WAIT_STATUSES
    return bool(_get(a, "wait_reason")) and not _get(a, "imported") and _get(a, "status") in WAIT_STATUSES \
        and not _get(a, "delete_requested")


def status_text(a) -> str:
    """The Status column (a replacement that passed its check but can't be confirmed isn't "waiting for its
    check")."""
    if _get(a, "status") == "replaced" and wait_shown(a) and _get(a, "wait_kind") == "confirm":
        return "Downloaded"
    return STATUS_TEXT.get(_get(a, "status"), _get(a, "status"))


def note_text(a) -> str:
    """The Note column: why it's waiting or kept (when known), else its note; imported history says what it does."""
    if _get(a, "imported") and _get(a, "status") == "needs_attention":
        return IMPORTED_PAUSE
    return (_get(a, "wait_reason") if wait_shown(a) else None) or _get(a, "note") or ""


class ReplacementsPage(QWidget):
    changed = Signal()

    def __init__(self, get_con, get_ctx, parent=None):
        super().__init__(parent)
        self.get_con, self.get_ctx = get_con, get_ctx
        self.progress: dict[int, str] = {}        # replacement -> how its download is getting on (from the window)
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
        self.acts.itemSelectionChanged.connect(self._acts_selected)
        c.add(self.acts, 1)
        row = QHBoxLayout()
        self.report_btn = QPushButton("Report broken download")
        self.report_btn.setToolTip("Copy the name of the release the new copy came from and open its indexer or "
                                   "tracker, so you can report it there")
        self.report_btn.setEnabled(False)
        self.report_btn.clicked.connect(self.report_download)
        row.addWidget(self.report_btn)
        self.arr_btn = QPushButton("Open in Sonarr/Radarr")
        self.arr_btn.setToolTip("Open this item's page in Sonarr/Radarr")
        self.arr_btn.setEnabled(False)
        self.arr_btn.clicked.connect(self.open_in_arr)
        row.addWidget(self.arr_btn)
        row.addStretch(1)
        groups = QPushButton("Release groups...")
        groups.setToolTip("The release groups behind broken files, and avoiding one in Sonarr/Radarr")
        groups.clicked.connect(self.show_groups)
        row.addWidget(groups)
        c.lay.addLayout(row)
        self.act_rows: dict[str, dict] = {}
        lay.addWidget(c, 3)

        c = Card("Quarantine")
        self.qinfo = QLabel("")
        self.qinfo.setObjectName("muted")
        self.qinfo.setWordWrap(True)             # (on one line it kept the window wider than a small screen)
        c.add(self.qinfo)
        self.q = QTableWidget(0, len(Q_COLS))
        self.q.setHorizontalHeaderLabels(Q_COLS)
        from .tables import setup_table
        setup_table(self.q, "quarantine_v3", defaults={0: 36, 1: 50, 2: 240, 3: 190, 4: 320, 5: 130, 6: 80})
        self.q.itemChanged.connect(self._q_ticked)
        c.add(self.q, 1)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.q_all = QCheckBox("Select all")
        self.q_all.setToolTip("Tick every quarantined file")
        self.q_all.clicked.connect(self._q_select_all)
        row.addWidget(self.q_all)
        self.q_count = QLabel("")
        self.q_count.setObjectName("muted")
        self.q_count.setMinimumWidth(80)
        row.addWidget(self.q_count)
        self.restore_btn = QPushButton("Restore")
        self.restore_btn.setToolTip("Put the ticked files back where they were")
        self.restore_btn.clicked.connect(self.restore)
        self.delete_btn = QPushButton("Ready to delete")
        self.delete_btn.setToolTip("Permanently delete the ticked files now, instead of waiting for the quarantine "
                                   "period")
        self.delete_btn.clicked.connect(self.ready_to_delete)
        o = QPushButton("Open quarantine folder")
        o.clicked.connect(self.open_q)
        dl = QPushButton("Deletion log")
        dl.setToolTip("Every file FrameMedic has permanently deleted, when, and why")
        dl.clicked.connect(self.open_deletions)
        for w in (self.restore_btn, self.delete_btn, o, dl):
            row.addWidget(w)
        row.addStretch(1)
        c.lay.addLayout(row)
        self.ticked: set[int] = set()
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
        keep_acts = self._selected_ids(self.acts)
        try:
            self._reload()
        finally:
            self._reselect(self.acts, keep_acts)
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
        self.act_rows = {str(a["id"]): dict(a) for a in rows}
        self.acts.setRowCount(0)
        self.acts._column_widths.fit_soon()
        for a in rows:
            i = self.acts.rowCount()
            self.acts.insertRow(i)
            vals = [str(a["id"]), a["label"] or os.path.basename(a["path"] or ""), self._status_cell(a),
                    fmt_ts(a["created"]), (a["reason"] or "")[:200], note_text(a)]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setToolTip(plain_tip(v if j != 1 else (a["path"] or "")))
                self.acts.setItem(i, j, it)
        q = engine.quarantine_list(con)
        self.q_rows = {x["id"]: x for x in q}
        try:
            cfg = self.get_ctx().cfg
        except Exception:                          # noqa: BLE001 - (settings unreadable: the defaults' wording)
            from .. import settings as settings_mod
            cfg = settings_mod.DEFAULTS
        try:
            brake = bool(engine.brake_message())
        except OSError:
            brake = False
        try:
            failing = bool(engine._failing_drive(con, self.get_ctx()))
        except Exception:                          # noqa: BLE001 - (display only)
            failing = False
        self.ticked &= set(self.q_rows)              # ticks survive a refresh; gone rows drop out
        self.q.blockSignals(True)
        self.q.setRowCount(0)
        self.q._column_widths.fit_soon()
        for x in q:
            i = self.q.rowCount()
            self.q.insertRow(i)
            tick = QTableWidgetItem()
            tick.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            tick.setCheckState(Qt.Checked if x["id"] in self.ticked else Qt.Unchecked)
            tick.setData(Qt.UserRole, x["id"])
            self.q.setItem(i, 0, tick)
            state = self._replacement_cell(x)
            when = engine.deletion_outlook(x, cfg, brake=brake, failing=failing)
            for j, v in enumerate([str(x["id"]), x["label"] or os.path.basename(x["path"]), state, when,
                                   fmt_ts(x["created"]), human_size(x["size"]), x["quarantine_path"]], start=1):
                it = QTableWidgetItem(v)
                it.setToolTip(plain_tip(v + ("\n\n" + engine.OUTLOOK_TIP if j == 4 else "")))
                self.q.setItem(i, j, it)
        self.q.blockSignals(False)
        self._q_update()
        self.qinfo.setText(f"{len(q)} files, {human_size(sum(x['size'] for x in q))}. Deleted says when each is "
                           "deleted, or why it isn't. Restore puts a file back where it was; Ready to delete removes "
                           "it for good now instead of after the quarantine period.")

    # ---- how each replacement's download is getting on (read in the background by the window)
    def _status_cell(self, a) -> str:
        t = status_text(a)
        p = self.progress.get(a["id"]) if a["status"] == "pending" else None
        return f"{t}: {p}" if p else t

    def _replacement_cell(self, x) -> str:
        if x.get("delete_requested"):
            return "deleting soon"
        state = REPLACEMENT_STATE.get(x["status"], x["status"])
        if x["status"] == "pending" and self.progress.get(x["id"]):
            return self.progress[x["id"]]
        if wait_shown(x) and x.get("wait_kind") != "kept":     # (why it's kept is in the Deleted column)
            state = ("downloaded" if x["status"] == "replaced" else state) + ". " + x["wait_reason"]
        return state

    def set_progress(self, d: dict):
        """New download progress: only the cells that show it change (the lists aren't rebuilt, so neither
        scrolling nor selection moves)."""
        self.progress = dict(d)
        for r in range(self.acts.rowCount()):
            it = self.acts.item(r, 0)
            a = self.act_rows.get(it.text()) if it else None
            cell = self.acts.item(r, 2)
            if a and cell and cell.text() != (t := self._status_cell(a)):
                cell.setText(t)
                cell.setToolTip(plain_tip(t))
        for r in range(self.q.rowCount()):
            it = self.q.item(r, 0)
            x = getattr(self, "q_rows", {}).get(it.data(Qt.UserRole)) if it else None
            cell = self.q.item(r, 3)
            if x and cell and cell.text() != (t := self._replacement_cell(x)):
                self.q.blockSignals(True)
                cell.setText(t)
                cell.setToolTip(plain_tip(t))
                self.q.blockSignals(False)

    # ---- ticking quarantined files
    def _q_ticked(self, item):
        if item.column() != 0:
            return
        i = item.data(Qt.UserRole)
        (self.ticked.add if item.checkState() == Qt.Checked else self.ticked.discard)(i)
        self._q_update()

    def _q_select_all(self, on: bool):
        self.ticked = set(self.q_rows) if on else set()
        self.q.blockSignals(True)
        for r in range(self.q.rowCount()):
            self.q.item(r, 0).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.q.blockSignals(False)
        self._q_update()

    def _q_update(self):
        n = len(self.ticked)
        rows = getattr(self, "q_rows", {})
        self.q_count.setText(f"{n} ticked" if n else "")
        self.q_all.setChecked(bool(rows) and n == len(rows))
        self.restore_btn.setEnabled(n > 0)
        self.delete_btn.setEnabled(n > 0)

    def _q_ids(self) -> list[int]:
        return sorted(self.ticked)

    def ready_to_delete(self):
        ids = self._q_ids()
        if not ids:
            return
        done = self._ask_and_delete(ids)
        self.reload()
        if done:
            self.changed.emit()

    def _ask_and_delete(self, ids: list[int]) -> bool:
        """False when you said no: nothing was deleted then."""
        con = self.get_con()
        engine.withdraw_deletion(con, ids)          # what you answer now counts, not what you answered earlier
        fresh = {a["id"]: a for a in con.execute(    # (without what a scan has settled since the list was updated)
            f"SELECT * FROM actions WHERE id IN ({','.join('?' * len(ids))}) AND status NOT IN {engine.QUARANTINE_OPEN}",
            ids).fetchall()}
        from ..util import quick_id
        unseen = engine.quarantine_unseen(fresh.values())
        ids = [i for i in ids if i in fresh and i not in unseen]
        if unseen and not ids:
            return self._take_off_the_list([fresh[i] for i in sorted(unseen)])
        if not ids:
            info(self, "Ready to delete", "There's nothing left to delete: the list had changed meanwhile.")
            return False
        seen = {i: quick_id(fresh[i]["quarantine_path"]) for i in ids}      # the files as they are now
        rows = [self.q_rows[i] for i in ids if i in self.q_rows]
        risky = {i: engine.deletion_risk(con, fresh[i]) for i in ids}
        risky = {i: why for i, why in risky.items() if why}         # checked now, not from the list
        size = sum(x["size"] for x in rows)
        if not confirm(self, "Ready to delete",
                       f"Permanently delete {len(rows)} quarantined file(s) ({human_size(size)})? This can't be "
                       "undone. Each deletion is written to the deletion log.", "Delete"):
            return False
        risky_ok = []
        if risky:
            names = "\n".join(f"\u2022 {self.q_rows[i]['label'] or os.path.basename(self.q_rows[i]['path'])}: {why}"
                               for i, why in list(risky.items())[:8] if i in self.q_rows)
            more = f"\n\u2022 and {len(risky) - 8} more" if len(risky) > 8 else ""
            safe_n = len(ids) - len(risky)
            pick = choose(self, "No good replacement for some",
                          f"For {len(risky)} of them there's no good replacement in your library right now, so the "
                          f"quarantined copy may be the only one:\n\n{names}{more}",
                          [f"Delete all {len(ids)}"] + ([f"Only the {safe_n} with a good replacement"] if safe_n else []))
            if pick is None:
                return False                    # Cancel or closing the box: nothing is deleted
            if pick == 0:
                risky_ok = list(risky)
            else:
                ids = [i for i in ids if i not in risky]
        res = engine.request_deletion(con, self.get_ctx(), ids, risky_ok, seen=seen)
        unseen |= set(res["unseen"])
        # what failed stays ticked; or only what can't be found, as the text says to press again for that
        self.ticked = set(unseen) or self.ticked - (set(ids) - {i for i, _m in res["failed"]})
        msg = f"Deleted {res['deleted']} file(s)."
        if res["waiting"]:
            msg = (f"A run is going, so {res['waiting']} file(s) will be deleted as soon as it finishes (or at the "
                   "start of the next run).")
        if res.get("kept"):
            msg += f"\n\n{len(res['kept'])} kept: they no longer had a good replacement when it came to deleting."
        if res["failed"]:
            msg += "\n\nCouldn't delete: " + "; ".join(m for _i, m in res["failed"][:5])
        if unseen:
            msg += (f"\n\n{self._unseen_text(len(unseen))} Nothing was done with {'them' if len(unseen) != 1 else 'it'}: "
                    "try again once the drive is back, or press Ready to delete now to take "
                    f"{'them' if len(unseen) != 1 else 'it'} off the list.")
        info(self, "Ready to delete", msg)
        return True

    @staticmethod
    def _unseen_text(n: int) -> str:
        return (f"{n} file{'s' if n != 1 else ''} can't be found right now: the drive or share may be offline, or "
                f"{'they were' if n != 1 else 'it was'} moved or removed.")

    def _take_off_the_list(self, rows: list) -> bool:
        """Ready to delete with only files that can't be found: an entry whose file won't come back can go."""
        waiting = sum(a["status"] in engine.STILL_FOLLOWED for a in rows)
        rows, n = [a for a in rows if a["status"] not in engine.STILL_FOLLOWED], len(rows) - waiting
        if not rows:
            info(self, "Ready to delete", f"{self._unseen_text(waiting)} Nothing was done. " + (
                "Its replacement hasn't passed its check yet, so it stays on the list until then." if waiting == 1 else
                "Their replacements haven't passed their checks yet, so they stay on the list until then."))
            return False
        names = "\n".join(f"\u2022 {a['label'] or os.path.basename(a['path'] or '')} "
                          f"(on {os.path.splitdrive(a['quarantine_path'])[0] or a['quarantine_path']})" for a in rows[:8])
        more = f"\n\u2022 and {n - 8} more" if n > 8 else ""
        stay = (f"\n\n{waiting} more can't be found either, but stay{'s' if waiting == 1 else ''} on the list until "
                f"{'its replacement has' if waiting == 1 else 'their replacements have'} passed the check." if waiting else "")
        if choose(self, "Ready to delete",
                  f"{self._unseen_text(n)}\n\n{names}{more}\n\nIf {'they' if n != 1 else 'it'} won't come back, you can take "
                  f"{'them' if n != 1 else 'it'} off the list. Nothing is deleted: a file that still exists stays where it "
                  f"is, but FrameMedic can't restore it any more.{stay}", ["Take off the list"], plain=True) is None:
            return False
        try:
            self.ticked -= set(engine.drop_unseen(self.get_con(), [a["id"] for a in rows]))
        except ValueError as e:
            info(self, "Ready to delete", str(e))
        return True

    def _report_target(self) -> dict | None:
        """The one selected replacement that has a downloaded copy from Sonarr/Radarr, else None."""
        ids = self._selected_ids(self.acts)
        a = self.act_rows.get(next(iter(ids))) if len(ids) == 1 else None
        return a if a and a.get("new_path") and a.get("service") else None

    def _acts_selected(self):
        self.report_btn.setEnabled(self._report_target() is not None)
        self.arr_btn.setEnabled(self._arr_target() is not None)

    def _arr_target(self) -> dict | None:
        """The one selected replacement, if it belongs to a Sonarr/Radarr item (never another database's)."""
        ids = self._selected_ids(self.acts)
        a = self.act_rows.get(next(iter(ids))) if len(ids) == 1 else None
        return a if a and a.get("service") and a.get("parent_id") and not a.get("imported") else None

    def open_in_arr(self):
        from .. import engine as eng
        from . import shell
        from .worker import run_job
        a = self._arr_target()
        if a is None:
            return
        ctx = self.get_ctx()

        def done(r):
            if isinstance(r, tuple):
                shell.open_url(r[1])
            else:
                info(self, "Open in Sonarr/Radarr", f"Can't open it: {r}.")
        run_job(self, lambda: eng.arr_page(ctx, service=a["service"], parent_id=a["parent_id"]), key="arr-page",
                on_done=done, on_fail=lambda e: info(self, "Open in Sonarr/Radarr",
                                                     "Can't open it: Sonarr/Radarr couldn't be asked."))

    def show_groups(self):
        from .dialog_groups import ReleaseGroupsDialog
        old = getattr(self, "_groups_dialog", None)
        # the last one is freed only once its Sonarr/Radarr work is over: a thread deleted while running aborts Qt
        if old is not None and not any(j.isRunning() for j in getattr(old, "_jobs", [])):
            old.deleteLater()
        d = self._groups_dialog = ReleaseGroupsDialog(self.get_con(), self.get_ctx(), self)
        d.exec()

    def report_download(self):
        a = self._report_target()
        if a is None:
            return
        if not confirm(self, "Report broken download",
                       "Only report a download you've checked yourself: FrameMedic's checks can be wrong.\n\n"
                       "FrameMedic looks up where the new copy came from in Sonarr/Radarr and copies the release "
                       "name; if the site is in your list (Settings > Replacement), your browser opens that "
                       "site's home page, where you report it."):
            return
        from .worker import run_job
        ctx = self.get_ctx()
        run_job(self, lambda: engine.release_of_action(ctx, a), key="report-download", busy=self.report_btn,
                on_done=self._show_release, on_fail=lambda e: error(self, "Report broken download", str(e)))

    def _show_release(self, r):
        if isinstance(r, str):
            choose(self, "Report broken download", r, [], plain=True)
            return
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices, QGuiApplication
        import urllib.parse
        from .. import settings as settings_mod
        text = f"Release: {r['title'] or '(no usable name recorded)'}\n\n"
        from ..clients import configured_site
        site = configured_site(r.get("site"), settings_mod.load().get("report", {}).get("my_sites"))
        host = urllib.parse.urlsplit(site).hostname if site else ""
        if site:
            text += f"Copy the release name, then search for it on {host} and report it there."
        else:
            text += ("Search for the release name on your indexer or tracker to report it there. To open the site from "
                     "here, list it under Settings > Replacement > Your indexer and tracker sites.")
        opener = (f"Copy name and open {host}" if r["title"] else f"Open {host}") if site else None
        options = ([opener] if opener else []) + (["Copy release name"] if r["title"] else [])
        pick = choose(self, "Report broken download", text, options, plain=True)
        if pick is None:
            return
        if r["title"]:
            QGuiApplication.clipboard().setText(r["title"])
        if options[pick] == opener:
            QDesktopServices.openUrl(QUrl(site))      # the site from your list, never a link from the history

    def restore(self):
        ids = self._q_ids()
        if not ids:
            return
        if not confirm(self, "Restore from quarantine",
                       f"Move {len(ids)} quarantined file(s) back to their original folder? If a replacement already "
                       "arrived, the restored copy is saved next to it with '.restored' in its name.\n\nRestored "
                       "files are left alone unless you mark them: Files > Replace on next run."):
            return
        con, ctx = self.get_con(), self.get_ctx()
        engine.withdraw_deletion(con, ids)          # (all at once: one can take seconds, and a scan can end meanwhile)
        msgs = []
        for i in ids:
            try:
                msgs.append(engine.restore_action(con, ctx, i))
            except Exception as e:
                msgs.append(f"#{i}: {e}")
        info(self, "Restore", "\n\n".join(msgs))
        self.ticked -= set(ids)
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
                open_path(p)
                return
        info(self, "Quarantine", "The quarantine folder doesn't exist yet (nothing has been quarantined).")

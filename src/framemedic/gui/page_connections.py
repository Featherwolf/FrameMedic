from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .. import credstore, settings as settings_mod
from ..clients import ApiError, Arr, Plex, read_kometa_section
from .widgets import Card, FormCard, alert_row, confirm, error, info, page_header, page_scroll
from .worker import run_job


class ConnectionDialog(QDialog):
    """Add/edit one Sonarr or Radarr instance."""

    def __init__(self, conn: dict, parent=None):
        super().__init__(parent)
        self.conn = dict(conn)
        self.conn["libraries"] = [dict(x) for x in conn.get("libraries", [])]
        kind = conn["kind"].capitalize()
        self.setWindowTitle(f"{kind} connection")
        self.resize(780, 600)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 12)
        lay.setSpacing(12)
        form = FormCard(f"{kind}", f"How FrameMedic reaches {kind}. The API key is stored in Windows Credential "
                                   "Manager.", label_width=110)
        self.name = QLineEdit(conn.get("name", kind))
        self.url = QLineEdit(conn.get("url", ""))
        self.url.setPlaceholderText("http://localhost:8989" if conn["kind"] == "sonarr" else "http://localhost:7878")
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        existing = credstore.connection_key(conn["id"]) if conn.get("id") else ""
        self.key.setPlaceholderText(f"saved ({credstore.mask(existing)})" if existing else
                                    f"From {kind} > Settings > General > API Key")
        self.enabled = QCheckBox()
        self.enabled.setChecked(conn.get("enabled", True))
        form.add("Name", self.name, expand=True)
        form.add("URL", self.url, expand=True)
        form.add("API key", self.key, expand=True)
        form.add_check("Enabled", self.enabled, "Switched-off connections aren't scanned or used for replacements.")
        row = QHBoxLayout()
        row.setSpacing(10)
        self.test_btn = QPushButton("Test and fetch library folders")
        self.test_btn.setObjectName("primary")
        self.test_btn.clicked.connect(self.test)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setObjectName("muted")
        row.addWidget(self.test_btn)
        row.addWidget(self.status, 1)
        form.add("", row, expand=True)
        lay.addWidget(form)
        g = Card("Library folders to scan",
                 f"{kind}'s root folders. If {kind} runs on another machine or in Docker, enter where each folder is "
                 "on this PC (a mapped drive or UNC path); leave it empty when it's the same path.")
        gl = g.lay
        self.libs = QTableWidget(0, 3)
        self.libs.setHorizontalHeaderLabels(["Scan", f"Folder in {kind}", "Same folder on this PC (if different)"])
        from .tables import setup_table
        setup_table(self.libs, "connection_libraries", defaults={0: 60, 1: 300}, select_rows=False, editable=True)
        gl.addWidget(self.libs)
        lay.addWidget(g, 1)
        self._fill_libs()
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setObjectName("primary")
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _fill_libs(self):
        self.libs.setRowCount(0)
        for lib in self.conn["libraries"]:
            i = self.libs.rowCount()
            self.libs.insertRow(i)
            cb = QTableWidgetItem()
            cb.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            cb.setCheckState(Qt.Checked if lib.get("enabled", True) else Qt.Unchecked)
            self.libs.setItem(i, 0, cb)
            p = QTableWidgetItem(lib.get("path", ""))
            p.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.libs.setItem(i, 1, p)
            self.libs.setItem(i, 2, QTableWidgetItem(lib.get("local", "")))

    def _collect_libs(self):
        out = []
        for i in range(self.libs.rowCount()):
            out.append({"path": self.libs.item(i, 1).text(), "local": (self.libs.item(i, 2).text() or "").strip(),
                        "enabled": self.libs.item(i, 0).checkState() == Qt.Checked})
        return out

    def _key(self):
        return self.key.text().strip() or (credstore.connection_key(self.conn["id"]) if self.conn.get("id") else "")

    def test(self):
        url, key = self.url.text().strip(), self._key()
        if not url or not key:
            self.status.setText("Enter the URL and API key first.")
            return
        self.test_btn.setEnabled(False)
        self.status.setText("Connecting...")
        arr = Arr(self.conn["kind"], url, key)

        def work():
            st = arr.status()
            roots = arr.root_folders()
            mm = arr.media_management()
            return st, roots, mm

        def done(res):
            st, roots, mm = res
            self.test_btn.setEnabled(True)
            app = st.get("appName") or self.conn["kind"].capitalize()
            notes = [f"Connected: {app} {st.get('version', '')}."]
            if not mm.get("recycleBin"):
                notes.append("Its recycle bin is off; that's fine, files are quarantined here before any delete.")
            if self.conn["kind"] == "radarr" and mm.get("autoUnmonitorPreviouslyDownloadedMovies"):
                notes.append("It unmonitors deleted movies; replacements re-monitor them before searching.")
            self.status.setText(" ".join(notes))
            known = {os.path.normcase(l["path"]): l for l in self._collect_libs()}
            libs = []
            for r in roots:
                p = r.get("path", "")
                old = known.get(os.path.normcase(p))
                libs.append(old or {"path": p, "local": "", "enabled": True})
            self.conn["libraries"] = libs
            self._fill_libs()

        def fail(e):
            self.test_btn.setEnabled(True)
            self.status.setText(f"Couldn't connect: {e}")

        run_job(self, work, on_done=done, on_fail=fail)

    def save(self):
        if not self.url.text().strip():
            error(self, "Connection", "Enter the URL.")
            return
        self.conn.update(name=self.name.text().strip() or self.conn["kind"].capitalize(),
                         url=self.url.text().strip(), enabled=self.enabled.isChecked(),
                         libraries=self._collect_libs())
        if self.key.text().strip():
            credstore.set_connection_key(self.conn["id"], self.key.text().strip())
        for lib in self.conn["libraries"]:
            target = lib["local"] or lib["path"]
            if lib["enabled"] and target and not os.path.isdir(target):
                if not confirm(self, "Folder not found",
                               f"{target} isn't reachable from this PC. Set the 'Same folder on this PC' column, "
                               "or save anyway?", "Save anyway"):
                    return
                break
        self.accept()


class ConnectionsPage(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(24, 20, 24, 24)
        lay.setSpacing(12)
        lay.addWidget(page_header(
            "Connections",
            "Sonarr and Radarr instances whose library folders are scanned, and that replace bad files. "
            "API keys and tokens are stored in Windows Credential Manager, never in a settings file."))
        self.alerts = QVBoxLayout()
        self.alerts.setSpacing(6)
        lay.addLayout(self.alerts)
        self.retry = None              # set by the main window: re-checks every connection
        self.health: dict = {}
        c = Card("Sonarr and Radarr")
        self.t = QTableWidget(0, 6)
        self.t.setHorizontalHeaderLabels(["Status", "Name", "Type", "URL", "Library folders", "Key"])
        from .tables import setup_table
        self.t_cw = setup_table(self.t, "connections")
        self.t.setMinimumHeight(180)
        self.t.doubleClicked.connect(lambda _: self.edit())
        c.add(self.t)
        row = QHBoxLayout()
        for text, fn in (("Add Sonarr", lambda: self.add("sonarr")), ("Add Radarr", lambda: self.add("radarr")),
                         ("Edit", self.edit), ("Remove", self.remove), ("Import from Kometa config...", self.import_kometa)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        c.lay.addLayout(row)
        lay.addWidget(c)

        g = FormCard("Plex (optional)", "Flags files Plex couldn't analyse (no duration or codec) so they're checked "
                                        "first, and pauses deep checks while Plex is transcoding.", label_width=110)
        self.plex_on = QCheckBox()
        self.plex_url = QLineEdit()
        self.plex_tok = QLineEdit()
        self.plex_tok.setEchoMode(QLineEdit.Password)
        g.add_check("Use Plex", self.plex_on)
        g.add("URL", self.plex_url, expand=True)
        g.add("Token", self.plex_tok, "Your Plex token (X-Plex-Token). Kometa's config has it, or see Plex's "
                                      "support article 'Finding an authentication token'.", expand=True)
        prow = QHBoxLayout()
        tb = QPushButton("Test")
        tb.clicked.connect(self.test_plex)
        sb = QPushButton("Save Plex settings")
        sb.setObjectName("primary")
        sb.clicked.connect(self.save_plex)
        self.plex_status = QLabel("")
        self.plex_status.setObjectName("muted")
        prow.setSpacing(8)
        prow.addWidget(tb)
        prow.addWidget(sb)
        prow.addWidget(self.plex_status, 1)
        g.add("", prow, expand=True)
        lay.addWidget(g)
        lay.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(page_scroll(inner))

    def reload(self):
        s = settings_mod.load()
        self.t.setRowCount(0)
        self.t_cw.fit_soon()
        from . import theme
        for conn in s["connections"]:
            i = self.t.rowCount()
            self.t.insertRow(i)
            libs = [(l.get("local") or l["path"]) for l in conn.get("libraries", []) if l.get("enabled", True)]
            h = self.health.get(conn["id"])
            if not conn.get("enabled", True):
                status, tip, color = "off", "This connection is switched off.", None
            elif h is None:
                status, tip, color = "checking...", "Not checked yet.", None
            elif h.get("ok"):
                status, tip, color = "\u2713 connected", f"{h['name']} {h.get('version', '')} answered.", \
                    theme.current["status"]["ok"]
            else:
                status, tip, color = "! can't connect", f"{h['problem']}. {h['advice']}", theme.current["status"]["corrupt"]
            vals = [status, conn["name"] + ("" if conn.get("enabled", True) else " (off)"), conn["kind"].capitalize(),
                    conn["url"], ", ".join(libs) or "none selected",
                    "saved" if credstore.connection_key(conn["id"]) else "missing"]
            for j, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setData(Qt.UserRole, conn["id"])
                it.setToolTip(tip if j == 0 else v)
                if j == 0 and color:
                    from PySide6.QtGui import QColor, QFont
                    it.setForeground(QColor(color))
                    f = QFont()
                    f.setBold(True)
                    it.setFont(f)
                self.t.setItem(i, j, it)
        self._show_alerts(s)
        self.plex_on.setChecked(s["plex"].get("enabled", False))
        self.plex_url.setText(s["plex"].get("url", ""))
        tok = credstore.plex_token()
        self.plex_tok.setText("")
        self.plex_tok.setPlaceholderText(f"saved ({credstore.mask(tok)})" if tok else "Plex token")

    def show_health(self, results: dict):
        self.health = results or {}
        self.reload()

    def _show_alerts(self, s):
        from .. import health
        while self.alerts.count():
            w = self.alerts.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        bad = health.failing(s, self.health)
        for r in bad:
            self.alerts.addWidget(alert_row(health.message(r), [("Try again", lambda: self.retry and self.retry())]))
        p = self.health.get("plex")
        if s["plex"].get("enabled") and p:
            from . import theme
            if p.get("ok"):
                self.plex_status.setText(f"\u2713 Connected: Plex {p.get('version', '')}")
                self.plex_status.setStyleSheet(f"color:{theme.current['status']['ok']};")
            else:
                self.plex_status.setText(f"! Can't connect: {p['problem']}.")
                self.plex_status.setStyleSheet(f"color:{theme.current['status']['corrupt']}; font-weight:600;")
        elif not s["plex"].get("enabled"):
            self.plex_status.setStyleSheet("")

    def _sel_id(self):
        r = self.t.currentRow()
        return self.t.item(r, 0).data(Qt.UserRole) if r >= 0 and self.t.item(r, 0) else None

    def add(self, kind):
        conn = settings_mod.new_connection(kind)
        d = ConnectionDialog(conn, self)
        if d.exec():
            s = settings_mod.load()
            s["connections"].append(d.conn)
            settings_mod.save(s)
            self.reload()
            self.changed.emit()

    def edit(self):
        cid = self._sel_id()
        if not cid:
            return
        s = settings_mod.load()
        conn = next(c for c in s["connections"] if c["id"] == cid)
        d = ConnectionDialog(conn, self)
        if d.exec():
            s["connections"] = [d.conn if c["id"] == cid else c for c in s["connections"]]
            settings_mod.save(s)
            self.reload()
            self.changed.emit()

    def remove(self):
        cid = self._sel_id()
        if not cid or not confirm(self, "Remove connection",
                                  "Remove this connection? Its library folders stop being scanned. "
                                  "Results already collected are kept.", "Remove"):
            return
        s = settings_mod.load()
        s["connections"] = [c for c in s["connections"] if c["id"] != cid]
        settings_mod.save(s)
        credstore.delete_secret(f"conn:{cid}")
        self.reload()
        self.changed.emit()

    def import_kometa(self):
        p, _ = QFileDialog.getOpenFileName(self, "Kometa config.yml", "", "YAML (*.yml *.yaml);;All files (*)")
        if not p:
            return
        with open(p, encoding="utf-8") as f:
            text = f.read()
        s = settings_mod.load()
        added = []
        for kind in ("sonarr", "radarr"):
            sec = read_kometa_section(text, kind)
            if sec.get("url") and sec.get("token"):
                if any(c["kind"] == kind and c["url"].rstrip("/") == sec["url"].rstrip("/") for c in s["connections"]):
                    continue
                conn = settings_mod.new_connection(kind, url=sec["url"])
                credstore.set_connection_key(conn["id"], sec["token"])
                try:
                    conn["libraries"] = [{"path": r["path"], "local": "", "enabled": True}
                                         for r in Arr(kind, sec["url"], sec["token"]).root_folders()]
                except ApiError:
                    pass
                s["connections"].append(conn)
                added.append(kind.capitalize())
        pl = read_kometa_section(text, "plex")
        if pl.get("token") and not credstore.plex_token():
            credstore.set_plex_token(pl["token"])
            s["plex"]["enabled"] = True
            added.append("Plex token")
        settings_mod.save(s)
        self.reload()
        self.changed.emit()
        info(self, "Import", ("Imported: " + ", ".join(added) + ". Check the library folders and the Plex URL "
                              "(Kometa often uses a Docker-only address).") if added else
             "Nothing new found in that file.")

    def save_plex(self):
        s = settings_mod.load()
        s["plex"]["enabled"] = self.plex_on.isChecked()
        s["plex"]["url"] = self.plex_url.text().strip() or "http://127.0.0.1:32400"
        settings_mod.save(s)
        if self.plex_tok.text().strip():
            credstore.set_plex_token(self.plex_tok.text().strip())
        self.reload()
        self.plex_status.setText("Saved.")
        self.changed.emit()

    def test_plex(self):
        tok = self.plex_tok.text().strip() or credstore.plex_token()
        url = self.plex_url.text().strip()
        self.plex_status.setText("Connecting...")
        run_job(self, lambda: Plex(url, tok).identity(),
                on_done=lambda r: self.plex_status.setText(f"Connected: Plex {r.get('version', '')}"),
                on_fail=lambda e: self.plex_status.setText(f"Couldn't connect: {e}"))

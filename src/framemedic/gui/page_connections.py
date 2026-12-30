from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
                               QRadioButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .. import credstore, settings as settings_mod
from ..clients import (NAME_RE, VERSION_RE, ApiError, Arr, MediaBrowser, Plex, has_key_run, read_kometa_section,
                       safe_field, safe_path, shares_saved_key)
from ..util import key_of

def _shown_libraries(conn: dict) -> list[dict]:
    """A connection's saved library folders, leaving out any that share a run of its key (an older version
    could have saved one from a server's reply)."""
    key = credstore.connection_key(conn["id"]) if conn.get("id") else ""
    return [lib for lib in conn.get("libraries", []) if isinstance(lib, dict)
            and not has_key_run(str(lib.get("path", "")) + " " + str(lib.get("local", "")), key)]


MOVED_UI = ("The address changed, so enter the API key again: FrameMedic only ever sends a key to the address it "
            "was saved for.")
UNCONFIRMED_UI = ("This key was saved by an older version: confirm its address on the Connections page, or enter "
                  "the key again here.")
from .tables import setup_table
from .widgets import Card, FormCard, alert_row, banner, confirm, error, info, page_header, page_scroll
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
        form = FormCard(f"{kind}", f"How FrameMedic reaches {kind}.", label_width=110)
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
        self.connected = QCheckBox()
        self.connected.setChecked(conn.get("connected", True))
        self.connected.toggled.connect(self._connected_changed)
        form.add("Name", self.name, expand=True)
        form.add_check(f"Connect to {kind}", self.connected,
                       f"Off: its folders are still scanned, but FrameMedic never contacts {kind}, so it can't "
                       "replace files there.")
        form.add("URL", self.url, expand=True)
        form.add("API key", self.key, expand=True)
        form.add_check("Enabled", self.enabled, "Switched-off connections aren't scanned or used for replacements.")
        row = QHBoxLayout()
        row.setSpacing(10)
        self.test_btn = QPushButton("Test and fetch library folders")
        self.test_btn.setObjectName("primary")
        self.test_btn.clicked.connect(self.test)
        self.status = QLabel("")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setObjectName("muted")
        row.addWidget(self.test_btn)
        row.addWidget(self.status, 1)
        form.add("", row, expand=True)
        lay.addWidget(form)
        g = Card("Library folders to scan",
                 f"Where each {kind} folder is on this PC, if the path differs (Docker, another machine).")
        gl = g.lay
        self.libs = QTableWidget(0, 3)
        self.libs.setHorizontalHeaderLabels(["Scan", f"Folder in {kind}", "Same folder on this PC (if different)"])
        setup_table(self.libs, "connection_libraries", defaults={0: 60, 1: 300}, select_rows=False, editable=True)
        gl.addWidget(self.libs)
        lrow = QHBoxLayout()
        ab = QPushButton("Add folder...")
        ab.clicked.connect(self._add_lib)
        rb = QPushButton("Remove folder")
        rb.clicked.connect(self._remove_lib)
        lrow.addWidget(ab)
        lrow.addWidget(rb)
        lrow.addStretch(1)
        gl.addLayout(lrow)
        lay.addWidget(g, 1)
        self._fill_libs()
        self._connected_changed(self.connected.isChecked())
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setObjectName("primary")
        bb.accepted.connect(self.save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _fill_libs(self):
        self.libs.setRowCount(0)
        self.conn["libraries"] = _shown_libraries(self.conn)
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

    def _connected_changed(self, on: bool):
        for w in (self.url, self.key):
            w.setEnabled(on)
        self.test_btn.setVisible(on)
        if not on:
            self.status.setText("Not connected: files in its folders are checked and reported, never replaced.")
        elif self.status.text().startswith("Not connected"):
            self.status.setText("")

    def _add_lib(self):
        p = QFileDialog.getExistingDirectory(self, "Library folder to scan")
        if not p:
            return
        p = os.path.normpath(p)
        libs = self._collect_libs()
        if any(os.path.normcase(l["local"] or l["path"]) == os.path.normcase(p) for l in libs):
            return
        self.conn["libraries"] = libs + [{"path": p, "local": "", "enabled": True}]
        self._fill_libs()

    def _remove_lib(self):
        r = self.libs.currentRow()
        if r < 0:
            return
        libs = self._collect_libs()
        del libs[r]
        self.conn["libraries"] = libs
        self._fill_libs()

    def _collect_libs(self):
        out = []
        for i in range(self.libs.rowCount()):
            out.append({"path": self.libs.item(i, 1).text(), "local": (self.libs.item(i, 2).text() or "").strip(),
                        "enabled": self.libs.item(i, 0).checkState() == Qt.Checked})
        return out

    def _key(self):
        """The key typed here, or the saved one if it was saved for this same address."""
        typed = self.key.text().strip()
        if typed or not self.conn.get("id"):
            return typed
        return credstore.connection_key_for(self.conn["id"], self.url.text().strip())[0]

    def _moved(self) -> bool:
        """A key is saved, but for another address (and none is typed)."""
        return bool(not self.key.text().strip() and self.conn.get("id") and credstore.connection_key(self.conn["id"])
                    and credstore.connection_key_for(self.conn["id"], self.url.text().strip())[1] == "moved")

    def _unconfirmed(self) -> bool:
        return bool(not self.key.text().strip() and self.conn.get("id") and
                    credstore.connection_key_for(self.conn["id"], self.url.text().strip())[1] == "unconfirmed")

    def test(self):
        url, key = self.url.text().strip(), self._key()
        if not url or not key:
            self.status.setText(MOVED_UI if url and self._moved() else UNCONFIRMED_UI if self._unconfirmed()
                                else "Enter the URL and API key first.")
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
            st = st if isinstance(st, dict) else {}
            app = self.conn["kind"].capitalize()                 # a fixed name, never one from the reply
            ver = safe_field(st.get("version"), key, VERSION_RE, 40)
            notes = [f"Connected: {app} {'' if shares_saved_key(ver, (url,)) else ver}".rstrip() + "."]
            if not mm.get("recycleBin"):
                notes.append("Its recycle bin is off; that's fine, files are quarantined here before any delete.")
            if self.conn["kind"] == "radarr" and mm.get("autoUnmonitorPreviouslyDownloadedMovies"):
                notes.append("It unmonitors deleted movies; replacements re-monitor them before searching.")
            self.status.setText(" ".join(notes))
            known = {os.path.normcase(l["path"]): l for l in self._collect_libs()}
            libs = []
            saved = credstore.connection_key(self.conn["id"]) if self.conn.get("id") else ""
            for r in roots if isinstance(roots, list) else []:
                p = safe_path(r.get("path") if isinstance(r, dict) else None, key)    # never a key-bearing path
                if not p or (saved and has_key_run(p, saved)):                          # nor one with the old key
                    continue
                old = known.get(os.path.normcase(p))
                libs.append(old or {"path": p, "local": "", "enabled": True})
            self.conn["libraries"] = libs
            self._fill_libs()

        def fail(e):
            self.test_btn.setEnabled(True)
            self.status.setText(f"Couldn't connect: {e}")

        run_job(self, work, key="test", busy=self.test_btn, on_done=done, on_fail=fail)

    def save(self):
        if self.connected.isChecked() and not self.url.text().strip():
            error(self, "Connection", "Enter the URL, or switch off 'Connect to' to only scan its folders.")
            return
        if self.connected.isChecked() and self._moved():
            error(self, "Connection", MOVED_UI)
            return
        keys = [k for k in (self.key.text().strip(),
                            credstore.connection_key(self.conn["id"]) if self.conn.get("id") else "") if k]
        libs = [lib for lib in self._collect_libs()
                if not any(has_key_run(f"{lib.get('path', '')} {lib.get('local', '')}", k) for k in keys)]
        self.conn.update(name=self.name.text().strip() or self.conn["kind"].capitalize(),
                         url=self.url.text().strip(), enabled=self.enabled.isChecked(),
                         connected=self.connected.isChecked(), libraries=libs)
        if self.key.text().strip():
            try:
                credstore.set_connection_key(self.conn["id"], self.key.text().strip(), self.url.text().strip())
            except ValueError as e:
                error(self, "Connection", f"The API key wasn't saved: {e}.")
                return
        s_now = settings_mod.load()
        for lib in self.conn["libraries"]:
            target = lib["local"] or lib["path"]
            why = settings_mod.folder_overlap(s_now, target, skip_conn=self.conn.get("id")) if lib["enabled"] else None
            if why and "quarantine" in why:
                error(self, "Folder", f"{target}: {why}")
                return
            if why and not confirm(self, "Folders overlap",
                                   f"{target}: {why} Files in both belong to the innermost folder. If it's the same "
                                   "folder, or either isn't connected, FrameMedic never sends them to Sonarr/Radarr. "
                                   "Save anyway?",
                                   "Save anyway"):
                return
        for lib in self.conn["libraries"]:
            target = lib["local"] or lib["path"]
            if lib["enabled"] and target and not os.path.isdir(target):
                if not confirm(self, "Folder not found",
                               f"{target} isn't reachable from this PC. Set the 'Same folder on this PC' column, "
                               "or save anyway?", "Save anyway"):
                    return
                break
        self.accept()


class MediaServerCard(FormCard):
    """Jellyfin or Emby (optional), like Plex: the files it couldn't read are checked first, and
    checks pause while it transcodes. Library folders map its paths to this PC's when they differ."""

    saved = Signal()

    def __init__(self, kind: str, parent=None):
        self.kind, self.name = kind, MediaBrowser.NAMES[kind]
        super().__init__(f"{self.name} (optional)",
                         f"Checks files {self.name} couldn't read first, and pauses while it transcodes.",
                         label_width=110, parent=parent)
        self.on = QCheckBox()
        self.url = QLineEdit()
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.add_check(f"Use {self.name}", self.on)
        self.add("URL", self.url, expand=True)
        self.add("API key", self.key, f"In {self.name}: Dashboard > API Keys.", expand=True)
        self.paths = QTableWidget(0, 2)
        self.paths.setHorizontalHeaderLabels([f"Folder in {self.name}", "Same folder on this PC"])
        self.paths_cw = setup_table(self.paths, f"{kind}_paths", defaults={0: 300}, select_rows=False, editable=True)
        self.paths.setMinimumHeight(72)
        self.paths.setMaximumHeight(150)
        self.add("Library folders", self.paths,
                 f"Only needed when {self.name} sees your drives under other paths (Docker, another PC). "
                 "Read folders fills the list.", expand=True, top=True)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.test_btn = QPushButton("Test")
        self.test_btn.clicked.connect(self.test)
        self.read_btn = QPushButton("Read folders")
        self.read_btn.clicked.connect(self.read_folders)
        sb = QPushButton(f"Save {self.name} settings")
        sb.setObjectName("primary")
        sb.clicked.connect(self.save)
        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        for w in (self.test_btn, self.read_btn, sb):
            row.addWidget(w)
        row.addWidget(self.status, 1)
        self.add("", row, expand=True)
        # unsaved edits survive the page's refreshes (connection checks reload it every few minutes)
        self._dirty, self._filling = False, False
        self.url.textEdited.connect(self._edited)
        self.key.textEdited.connect(self._edited)
        self.on.clicked.connect(self._edited)
        self.paths.itemChanged.connect(lambda *_: None if self._filling else self._edited())

    def _edited(self, *_):
        self._dirty = True

    # ---- show
    def reload(self, s: dict, force: bool = False):
        if self._dirty and not force:
            return
        self._dirty = False
        conf = s.get(self.kind, {})
        self.on.setChecked(bool(conf.get("enabled")))
        self.url.setText(conf.get("url", ""))
        key = credstore.media_key(self.kind)
        self.key.setText("")
        self.key.setPlaceholderText(f"saved ({credstore.mask(key)})" if key else f"{self.name} API key")
        self._fill([(p.get("server", ""), p.get("local", "")) for p in conf.get("paths") or []
                    if isinstance(p, dict)])

    def show_health(self, r: dict | None, enabled: bool):
        from . import theme
        if enabled and r:
            if r.get("ok"):
                self.status.setText(f"\u2713 Connected: {self.name} {r.get('version', '')}")
                self.status.setStyleSheet(f"color:{theme.current['status']['ok']};")
            else:
                self.status.setText(f"! Can't connect: {r['problem']}.")
                self.status.setStyleSheet(f"color:{theme.current['status']['corrupt']}; font-weight:600;")
        elif not enabled:
            self.status.setStyleSheet("")

    def _fill(self, pairs: list[tuple[str, str]]):
        self._filling = True
        try:
            self.paths.setRowCount(0)
            for server, local in pairs:
                i = self.paths.rowCount()
                self.paths.insertRow(i)
                a = QTableWidgetItem(server)
                a.setFlags(a.flags() & ~Qt.ItemIsEditable)
                self.paths.setItem(i, 0, a)
                self.paths.setItem(i, 1, QTableWidgetItem(local))
        finally:
            self._filling = False
        self.paths_cw.fit_soon()

    def pairs(self) -> list[dict]:
        out = []
        for i in range(self.paths.rowCount()):
            server = (self.paths.item(i, 0) or QTableWidgetItem("")).text().strip()
            local = (self.paths.item(i, 1) or QTableWidgetItem("")).text().strip()
            if server:
                out.append({"server": server, "local": os.path.normpath(local) if local else ""})
        return out

    # ---- actions
    def _client(self) -> MediaBrowser | None:
        """A client with the key typed here, or the saved key if it was saved for this same address."""
        url = self.url.text().strip()
        key = self.key.text().strip() or credstore.media_key_for(self.kind, url)[0]
        if not key:
            state = credstore.media_key_for(self.kind, url)[1]
            self.status.setText(MOVED_UI if state == "moved" else UNCONFIRMED_UI if state == "unconfirmed"
                                else f"Enter the {self.name} API key first.")
            return None
        return MediaBrowser(self.kind, url, key)

    def save(self):
        url = self.url.text().strip() or "http://127.0.0.1:8096"
        if self.on.isChecked() and not self.key.text().strip() and credstore.media_key(self.kind) and \
                credstore.media_key_for(self.kind, url)[1] == "moved":
            error(self, self.name, MOVED_UI)
            return
        s = settings_mod.load()
        conf = s[self.kind]
        conf["enabled"] = self.on.isChecked()
        conf["url"] = url
        conf["paths"] = self.pairs()
        settings_mod.save(s)
        if self.key.text().strip():
            try:
                credstore.set_media_key(self.kind, self.key.text().strip(), url)
            except ValueError as e:
                error(self, self.name, f"The API key wasn't saved: {e}.")
                return
        self.reload(settings_mod.load(), force=True)
        self.status.setText("Saved.")
        self.saved.emit()

    def test(self):
        c = self._client()
        if c is None:
            return
        self.status.setText("Connecting...")
        run_job(self, c.identity, key=f"{self.kind}-test", busy=self.test_btn,
                on_done=lambda r: self.status.setText(f"Connected: {self.name} {r.get('version', '')}"),
                on_fail=lambda e: self.status.setText(f"Couldn't connect: {e}"))

    def read_folders(self):
        """Fill the list from the server's libraries, keeping what's set and suggesting the rest: the same
        path when this PC has it, or a library folder here with the same name."""
        c = self._client()
        if c is None:
            return
        self.status.setText("Reading folders...")
        have = {p["server"]: p["local"] for p in self.pairs()}
        roots = list(settings_mod.library_roots(settings_mod.load()))

        def work():
            """The server's folders with a suggestion for each, worked out here, off the window's thread. The
            server's paths are only compared with your library folders, never looked up on disk."""
            rootkeys = [key_of(r) for r in roots]

            def suggest(server: str) -> str:
                if have.get(server):
                    return have[server]
                if not server.startswith("/"):
                    k = key_of(server)
                    if any(k == r or k.startswith(r + os.sep) for r in rootkeys):
                        return ""                           # the same path is a library here: nothing to map
                leaf = server.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
                match = [r for r in roots if os.path.basename(os.path.normpath(r)).lower() == leaf]
                return match[0] if len(match) == 1 else ""
            return [(f, suggest(f)) for f in c.library_folders()]

        def done(pairs):
            self._fill(pairs)
            self._dirty = True                              # not saved yet
            self.status.setText(f"{len(pairs)} folder(s) found. Check the folders on this PC, then save.")
        run_job(self, work, key=f"{self.kind}-folders", busy=self.read_btn, on_done=done,
                on_fail=lambda e: self.status.setText(f"Couldn't read the folders: {e}"))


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
            "Sonarr, Radarr, folders to scan, and optional media servers. Keys stay in Windows Credential "
            "Manager."))
        self.alerts = QVBoxLayout()
        self.alerts.setSpacing(6)
        lay.addLayout(self.alerts)
        # folders FrameMedic can't replace files in: say so, and let the user pick report-only or hold
        self.noarr = Card()
        self.noarr_text = banner("", "warn")
        self.noarr.add(self.noarr_text)
        q = QLabel("When FrameMedic finds a broken file in these folders (in Auto-replace mode):")
        q.setWordWrap(True)
        self.noarr.add(q)
        self.noarr_report = QRadioButton("Report it only (nothing is moved)")
        self.noarr_hold = QRadioButton("Hold it in quarantine: moved out of the library and kept until you restore "
                                       "it or replace it yourself. Never deleted.")
        for b in (self.noarr_report, self.noarr_hold):
            self.noarr.add(b)
        self.noarr_group = QButtonGroup(self)
        self.noarr_group.addButton(self.noarr_report)
        self.noarr_group.addButton(self.noarr_hold)
        self.noarr_report.toggled.connect(self._save_noarr)
        lay.addWidget(self.noarr)
        self.retry = None              # set by the main window: re-checks every connection
        self.health: dict = {}
        c = Card("Sonarr and Radarr", "Broken files in their library folders are replaced: Sonarr/Radarr get a new "
                                      "copy (in Auto-replace mode).")
        self.t = QTableWidget(0, 6)
        self.t.setHorizontalHeaderLabels(["Status", "Name", "Type", "URL", "Library folders", "Key"])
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

        fc = Card("Folders without Sonarr or Radarr",
                  "Scanned and reported only: broken files here aren't replaced (no Sonarr/Radarr to get a new copy).")
        self.folders = QTableWidget(0, 2)
        self.folders.setHorizontalHeaderLabels(["Scan", "Folder"])
        self.f_cw = setup_table(self.folders, "standalone_folders", defaults={0: 60}, select_rows=True)
        self.folders.setMinimumHeight(110)
        self.folders.itemChanged.connect(self._folder_toggled)
        fc.add(self.folders)
        frow = QHBoxLayout()
        for text, fn in (("Add folder...", self.add_folder), ("Remove", self.remove_folder)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            frow.addWidget(b)
        frow.addStretch(1)
        fc.lay.addLayout(frow)
        lay.addWidget(fc)

        g = FormCard("Plex (optional)", "Checks files Plex couldn't analyse first, and pauses while Plex transcodes.",
                     label_width=110)
        self.plex_on = QCheckBox()
        self.plex_url = QLineEdit()
        self.plex_tok = QLineEdit()
        self._plex_dirty = False

        def plex_edited(*_):
            self._plex_dirty = True
        self.plex_on.clicked.connect(plex_edited)
        self.plex_url.textEdited.connect(plex_edited)
        self.plex_tok.textEdited.connect(plex_edited)
        self.plex_tok.setEchoMode(QLineEdit.Password)
        g.add_check("Use Plex", self.plex_on)
        g.add("URL", self.plex_url, expand=True)
        g.add("Token", self.plex_tok, "Your X-Plex-Token. Kometa's config has it.", expand=True)
        prow = QHBoxLayout()
        tb = self.plex_test_btn = QPushButton("Test")
        tb.clicked.connect(self.test_plex)
        sb = QPushButton("Save Plex settings")
        sb.setObjectName("primary")
        sb.clicked.connect(self.save_plex)
        self.plex_status = QLabel("")
        self.plex_status.setTextFormat(Qt.PlainText)
        self.plex_status.setObjectName("muted")
        prow.setSpacing(8)
        prow.addWidget(tb)
        prow.addWidget(sb)
        prow.addWidget(self.plex_status, 1)
        g.add("", prow, expand=True)
        lay.addWidget(g)
        self.media_cards = {}
        for kind in ("jellyfin", "emby"):
            card = MediaServerCard(kind)
            card.saved.connect(self.changed.emit)
            self.media_cards[kind] = card
            lay.addWidget(card)
        from .card_service import ServiceCard
        self.service_cards = {}
        for kind in ("sabnzbd", "bazarr", "tdarr"):
            card = ServiceCard(kind)
            card.saved.connect(self.changed.emit)
            self.service_cards[kind] = card
            lay.addWidget(card)
        from .card_notify import NotifyCard
        self.notify_card = NotifyCard()
        self.notify_card.saved.connect(self.changed.emit)
        lay.addWidget(self.notify_card)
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
            libs = [(l.get("local") or l["path"]) for l in _shown_libraries(conn) if l.get("enabled", True)]
            from .. import health as health_mod
            h = health_mod.result_for(self.health, conn["id"], conn.get("url", ""))
            demo = os.environ.get("FRAMEMEDIC_DEMO") == "1"        # screenshots: invented connections
            if demo:
                h = {"ok": True, "name": conn["kind"].capitalize(), "version": "4.0"}
            linked = conn.get("connected", True)
            if not conn.get("enabled", True):
                status, tip, color = "off", "This connection is switched off.", None
            elif not linked:
                status, tip, color = "scan only", ("Not connected: its folders are scanned and reported, but "
                                                   "files can't be replaced."), None
            elif h is None:
                status, tip, color = "checking...", "Not checked yet.", None
            elif h.get("ok"):
                status, tip, color = "\u2713 connected", f"{h['name']} {h.get('version', '')} answered.", \
                    theme.current["status"]["ok"]
            else:
                status, tip, color = "! can't connect", f"{h['problem']}. {h['advice']}", theme.current["status"]["corrupt"]
            vals = [status, conn["name"] + ("" if conn.get("enabled", True) else " (off)"), conn["kind"].capitalize(),
                    conn["url"] if linked else "-", ", ".join(libs) or "none selected",
                    self._key_text(conn, demo) if linked else "not used"]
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
        self._show_folders(s)
        if not self._plex_dirty:                 # unsaved Plex edits survive the page's refreshes
            self.plex_on.setChecked(s["plex"].get("enabled", False))
            self.plex_url.setText(s["plex"].get("url", ""))
            tok = credstore.plex_token()
            self.plex_tok.setText("")
            self.plex_tok.setPlaceholderText(f"saved ({credstore.mask(tok)})" if tok else "Plex token")
        self.notify_card.reload(s)
        for card in self.service_cards.values():
            card.reload(s)
        for card in self.media_cards.values():
            card.reload(s)
            from .. import health as health_mod
            card.show_health(health_mod.result_for(self.health, card.kind, s.get(card.kind, {}).get("url", "")),
                             bool(s.get(card.kind, {}).get("enabled")))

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
        demo = bool(os.environ.get("FRAMEMEDIC_DEMO"))
        old = [] if demo else credstore.unconfirmed(s)
        if old:
            self.alerts.addWidget(alert_row(
                "Keys saved by an older version aren't used until you confirm the address each belongs to: " +
                ", ".join(f"{label} ({origin or url})" for _, label, url, origin, _ in old) + ".",
                [("Confirm addresses", self.confirm_keys)]))
        for text in settings_mod.doubled_texts(s, resolve=False):
            self.alerts.addWidget(alert_row(text, kind="err" if s.get("mode") == "replace" else "warn"))
        bad = health.failing(s, self.health)
        for r in bad:
            self.alerts.addWidget(alert_row(health.message(r), [("Try again", lambda: self.retry and self.retry())]))
        p = health.result_for(self.health, "plex", s["plex"].get("url", ""))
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

    def _show_folders(self, s):
        self.folders.blockSignals(True)
        self.folders.setRowCount(0)
        for f in s.get("folders", []):
            i = self.folders.rowCount()
            self.folders.insertRow(i)
            cb = QTableWidgetItem()
            cb.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            cb.setCheckState(Qt.Checked if f.get("enabled", True) else Qt.Unchecked)
            self.folders.setItem(i, 0, cb)
            p = QTableWidgetItem(f["path"])
            p.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.folders.setItem(i, 1, p)
        self.folders.blockSignals(False)
        self.f_cw.fit_soon()
        unlinked = settings_mod.unlinked_roots(s)
        self.noarr.setVisible(bool(unlinked))
        if unlinked:
            shown = ", ".join(unlinked[:4]) + (f" and {len(unlinked) - 4} more" if len(unlinked) > 4 else "")
            self.noarr_text.setText(f"FrameMedic can't replace files in {len(unlinked)} folder"
                                    f"{'s' if len(unlinked) != 1 else ''} because "
                                    f"{'they aren' if len(unlinked) != 1 else 'it isn'}'t connected to Sonarr or "
                                    f"Radarr: {shown}.")
        self.noarr_group.blockSignals(True)
        hold = s["replace"].get("without_arr") == "quarantine"
        self.noarr_hold.setChecked(hold)
        self.noarr_report.setChecked(not hold)
        self.noarr_group.blockSignals(False)

    def _save_noarr(self, *_):
        s = settings_mod.load()
        want = "quarantine" if self.noarr_hold.isChecked() else "report"
        if s["replace"].get("without_arr") != want:
            s["replace"]["without_arr"] = want
            settings_mod.save(s)
            self.changed.emit()

    def add_folder(self):
        p = QFileDialog.getExistingDirectory(self, "Library folder to scan (without Sonarr or Radarr)")
        if not p:
            return
        p = os.path.normpath(p)
        s = settings_mod.load()
        why = settings_mod.folder_overlap(s, p)
        if why:
            error(self, "Folder", why)
            return
        s.setdefault("folders", []).append({"path": p, "enabled": True})
        settings_mod.save(s)
        self.reload()
        self.changed.emit()

    def remove_folder(self):
        r = self.folders.currentRow()
        if r < 0 or not confirm(self, "Remove folder", "Stop scanning this folder? Results already collected are "
                                                       "kept.", "Remove"):
            return
        s = settings_mod.load()
        del s["folders"][r]
        settings_mod.save(s)
        self.reload()
        self.changed.emit()

    def _folder_toggled(self, item):
        if item.column() != 0:
            return
        s = settings_mod.load()
        if item.row() < len(s.get("folders", [])):
            s["folders"][item.row()]["enabled"] = item.checkState() == Qt.Checked
            settings_mod.save(s)
            self._show_folders(s)
            self.changed.emit()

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
        added = import_kometa_dialog(self)
        if added is None:
            return
        self.reload()
        self.changed.emit()

    @staticmethod
    def _key_text(conn: dict, demo: bool) -> str:
        if demo:
            return "saved"
        state = credstore.connection_key_for(conn["id"], conn.get("url", ""))[1]
        return {"ok": "saved", "moved": "address changed: enter it again",
                "unconfirmed": "confirm its address"}.get(state, "missing")

    def confirm_keys(self):
        """Keys saved by an older version: you confirm, once, the address each belongs to."""
        s = settings_mod.load()
        old = credstore.unconfirmed(s)
        if not old:
            self.reload()
            return
        for name, label, url, origin, stamp in old:           # one at a time, each with its exact address
            if not origin:
                error(self, "Confirm addresses", f"{label}: its address ({url}) isn't a full http:// or https:// "
                      "address. Edit it, then enter its key again.")
                continue
            if not confirm(self, "Confirm address",
                           f"{label}'s key was saved by an older version of FrameMedic.\n\nDoes it belong to\n"
                           f"{origin}\n\nOnly confirm an address you recognise. Otherwise choose Cancel, then edit "
                           "the connection and enter its key again.", "Confirm"):
                continue
            try:
                credstore.confirm(name, url, stamp)
            except ValueError as e:
                error(self, "Confirm addresses", f"{label}: {e}.")
        self.reload()
        self.changed.emit()
        if self.retry:
            self.retry()

    def save_plex(self):
        url = self.plex_url.text().strip() or "http://127.0.0.1:32400"
        if self.plex_on.isChecked() and not self.plex_tok.text().strip() and credstore.plex_token() and \
                credstore.plex_token_for(url)[1] == "moved":
            error(self, "Plex", MOVED_UI.replace("API key", "Plex token").replace("a key", "a token"))
            return
        s = settings_mod.load()
        s["plex"]["enabled"] = self.plex_on.isChecked()
        s["plex"]["url"] = url
        settings_mod.save(s)
        if self.plex_tok.text().strip():
            try:
                credstore.set_plex_token(self.plex_tok.text().strip(), url)
            except ValueError as e:
                error(self, "Plex", f"The token wasn't saved: {e}.")
                return
        self._plex_dirty = False
        self.reload()
        self.plex_status.setText("Saved.")
        self.changed.emit()

    def test_plex(self):
        url = self.plex_url.text().strip()
        tok = self.plex_tok.text().strip() or credstore.plex_token_for(url)[0]
        if not tok:
            state = credstore.plex_token_for(url)[1]
            self.plex_status.setText(MOVED_UI.replace("API key", "Plex token").replace("a key", "a token")
                                     if state == "moved" else UNCONFIRMED_UI.replace("key", "token")
                                     if state == "unconfirmed" else "Enter the Plex token first.")
            return
        self.plex_status.setText("Connecting...")
        run_job(self, lambda: Plex(url, tok).identity(), key="plex-test", busy=self.plex_test_btn,
                on_done=lambda r: self.plex_status.setText(          # (screened by Plex.identity)
                    f"Connected: Plex {(r if isinstance(r, dict) else {}).get('version') or ''}".rstrip()),
                on_fail=lambda e: self.plex_status.setText(f"Couldn't connect: {e}"))


def import_kometa_file(path: str) -> dict[str, list[str]]:
    """Add the Sonarr, Radarr and Plex details from a Kometa config.yml. Returns what was "added", and what wasn't: "there" (one
    of its library folders is connected already, so usually it's that very server under another address) and "unusable" (its
    address isn't one FrameMedic uses: it's never even looked up)."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    s = settings_mod.load()
    added, there, unusable = [], [], []
    for kind in ("sonarr", "radarr"):
        sec = read_kometa_section(text, kind)
        if sec.get("url") and sec.get("token"):
            if any(c["kind"] == kind and c["url"].rstrip("/") == sec["url"].rstrip("/") for c in s["connections"]):
                continue
            if not credstore.origin_of(sec["url"]):
                unusable.append(kind.capitalize())
                continue
            conn = settings_mod.new_connection(kind, url=sec["url"])
            try:
                conn["libraries"] = [{"path": p, "local": "", "enabled": True}
                                     for r in Arr(kind, sec["url"], sec["token"]).root_folders()
                                     for p in [safe_path(r.get("path") if isinstance(r, dict) else None,
                                                         sec["token"])] if p]
            except ApiError:
                pass
            have = {key_of(lib.get("path") or "") for c in s["connections"] if c["kind"] == kind and c.get("enabled", True)
                    for lib in c.get("libraries") or []}
            if any(key_of(lib["path"]) in have for lib in conn["libraries"]):
                there.append(kind.capitalize())
                continue
            credstore.set_connection_key(conn["id"], sec["token"], sec["url"])
            s["connections"].append(conn)
            added.append(kind.capitalize())
    pl = read_kometa_section(text, "plex")
    if pl.get("token") and pl.get("url") and not credstore.origin_of(pl["url"]) and not credstore.plex_token():
        unusable.append("Plex")
    if pl.get("token") and pl.get("url") and credstore.origin_of(pl["url"]) and not credstore.plex_token():
        s["plex"]["url"] = pl["url"]
        credstore.set_plex_token(pl["token"], pl["url"])
        s["plex"]["enabled"] = True
        added.append("Plex token")
    settings_mod.save(s)
    return {"added": added, "there": there, "unusable": unusable}


def import_kometa_dialog(parent) -> list[str] | None:
    p, _ = QFileDialog.getOpenFileName(parent, "Kometa config.yml", "", "YAML (*.yml *.yaml);;All files (*)")
    if not p:
        return None
    try:
        got = import_kometa_file(p)
    except (OSError, UnicodeDecodeError) as e:
        error(parent, "Import", f"Couldn't read that file: {e}")
        return None
    text = []
    if got["added"]:
        text.append("Imported: " + ", ".join(got["added"]) + ". Check the library folders and the Plex URL (Kometa often uses "
                    "a Docker-only address).")
    text += [f"{app} wasn't added: one of its library folders is connected already. Usually it's the same server under "
             f"another address; if it isn't, use Add {app}." for app in got["there"]]
    text += [f"{app} wasn't added: its address in that file can't be used. It has to start with http:// or https://, and "
             "can't have a user name or password in it." for app in got["unusable"]]
    info(parent, "Import", "\n\n".join(text) or "Nothing new found in that file.")
    return got["added"]

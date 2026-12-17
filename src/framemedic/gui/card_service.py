"""Connections > SABnzbd and Bazarr (optional, 0.4.0): an address and a key, kept in Credential Manager."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton

from .. import credstore, settings as settings_mod
from ..clients import Bazarr, Sabnzbd, Tdarr
from .widgets import FormCard
from .worker import run_job

SERVICES = {
    "sabnzbd": (Sabnzbd, "SABnzbd (optional)",
                "When a broken file is replaced, SABnzbd's history says whether its download had to be repaired. "
                "Read only.",
                "Its full API key (Config > General > Security), not the NZB key."),
    "bazarr": (Bazarr, "Bazarr (optional)",
               "Once a replacement's new copy passes its check, Bazarr searches subtitles for it. Only with one "
               "Sonarr (or Radarr), the same one Bazarr uses: Bazarr's ids are that one's.",
               "Settings > General > Security > API key."),
    "tdarr": (Tdarr, "Tdarr (optional)",
              "Files Tdarr is working on aren't checked; each is checked once Tdarr is done with it, and a broken "
              "file it transcoded names its flow (in Details). Read only.",
              "Only if Tdarr's sign-in is on (Tools > API Keys); leave it empty otherwise."),
}
KEY_OPTIONAL = {"tdarr"}
WITH_PATHS = {"tdarr"}


class ServiceCard(FormCard):
    saved = Signal()

    def __init__(self, kind: str, parent=None):
        self.kind = kind
        self.cls, title, sub, key_hint = SERVICES[kind]
        super().__init__(title, sub, label_width=110, parent=parent)
        self.on = QCheckBox()
        self.url = QLineEdit()
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.Password)
        self.add_check(f"Use {self.cls.name}", self.on)
        self.add("URL", self.url, expand=True)
        self.add("API key", self.key, key_hint + " Kept in Windows Credential Manager.", expand=True)
        self.paths = None
        if kind in WITH_PATHS:
            self.paths = QPlainTextEdit()
            self.paths.setPlaceholderText("/media/tv = T:\\TV Shows")
            self.paths.setFixedHeight(64)
            self.paths.textChanged.connect(self._edited)
            self.add("Path mapping", self.paths, "Only for Tdarr in Docker or on another PC: one per line, its folder "
                                                 "= the same folder on this PC.", expand=True, top=True)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.test_btn = QPushButton("Test")
        self.test_btn.clicked.connect(self.test)
        save = QPushButton(f"Save {self.cls.name} settings")
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        self.status = QLabel("")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        row.addWidget(self.test_btn)
        row.addWidget(save)
        row.addWidget(self.status, 1)
        self.add("", row, expand=True)
        self._dirty = False
        self.on.clicked.connect(self._edited)
        self.url.textEdited.connect(self._edited)
        self.key.textEdited.connect(self._edited)

    def _edited(self, *_):
        self._dirty = True

    def reload(self, s: dict, force: bool = False):
        if self._dirty and not force:              # unsaved edits survive the page's refreshes
            return
        c = s.get(self.kind) or {}
        self.on.setChecked(bool(c.get("enabled")))
        self.url.setText(c.get("url") or "")
        if self.paths is not None:
            self.paths.blockSignals(True)
            self.paths.setPlainText("\n".join(f"{p.get('server', '')} = {p.get('local', '')}" for p in
                                               (c.get("paths") or []) if isinstance(p, dict)))
            self.paths.blockSignals(False)
        self.key.setText("")
        saved = credstore._key_only(self.kind)
        self.key.setPlaceholderText(f"saved ({credstore.mask(saved)})" if saved else "API key")
        self._dirty = False

    def _state(self, url: str) -> str:
        return credstore.key_for(self.kind, url)[1]

    def save(self) -> bool:
        url = self.url.text().strip()
        if not credstore.origin_of(url):
            self.status.setText("Enter a full http:// or https:// address.")
            return False
        key = self.key.text().strip()
        state = self._state(url)
        drop_old = self.kind in KEY_OPTIONAL and self.on.isChecked() and not key and state in ("moved", "unconfirmed")
        if self.on.isChecked() and not key and state != "ok" and not (self.kind in KEY_OPTIONAL and state == "missing") \
                and not drop_old:
            self.status.setText("Enter the API key (again, if the address changed).")
            return False
        maps = []
        if self.paths is not None:
            for line in self.paths.toPlainText().splitlines():
                if not line.strip():
                    continue
                server, sep, local = line.partition(" = ") if " = " in line else line.partition("=")
                if not sep or not server.strip() or not local.strip() or not settings_mod.os.path.isabs(local.strip()):
                    self.status.setText(f"Each mapping is: Tdarr's folder = this PC's folder (a full path). "
                                        f"Not: {line.strip()[:60]}")
                    return False
                maps.append({"server": server.strip(), "local": local.strip()})
        if drop_old:                     # (an optional key saved for an old address: no key now)
            credstore.delete_secret(credstore._v2(self.kind))
            credstore.delete_old(self.kind)
        if key:
            try:
                credstore._save(self.kind, key, url)
            except (ValueError, OSError) as e:
                self.status.setText(f"The key wasn't saved: {e}.")
                return False
        s = settings_mod.load()
        s.setdefault(self.kind, {}).update(enabled=self.on.isChecked(), url=url)
        if self.paths is not None:
            s[self.kind]["paths"] = maps
        settings_mod.save(s)
        self._dirty = False
        self.reload(s, force=True)
        self.status.setText("Saved." + (" The key saved for its old address was removed: enter it again if "
                                        "Tdarr's sign-in is on." if drop_old else ""))
        self.saved.emit()
        return True

    def test(self):
        url = self.url.text().strip()
        if not credstore.origin_of(url):
            self.status.setText("Enter a full http:// or https:// address.")
            return
        key = self.key.text().strip() or credstore.key_for(self.kind, url)[0]
        if not key and self.kind in KEY_OPTIONAL and self._state(url) == "missing":
            key = ""
        elif not key:
            self.status.setText("Enter the API key first." if self._state(url) == "missing" else
                                "The address changed since its key was saved: enter the key again.")
            return
        self.status.setText("Connecting...")
        run_job(self, lambda: self.cls(url, key).test(), key=f"{self.kind}-test", busy=self.test_btn,
                on_done=lambda ok: self.status.setText("Connected." if ok else "It answered, but not as expected."),
                on_fail=lambda e: self.status.setText(f"Couldn't connect: {e}" + (
                    " (its certificate isn't trusted by Windows: use its http:// address, or a trusted certificate)"
                    if "SSLCert" in str(e) else "")))

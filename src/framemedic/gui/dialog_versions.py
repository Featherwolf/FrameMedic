"""What's new in this version, and installing an earlier (or any published) version."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QSplitter, QTextBrowser, QVBoxLayout)

from .. import __version__, updater, whatsnew
from .widgets import confirm
from .worker import run_job


class WhatsNewDialog(QDialog):
    """The release notes for this version (and any versions since the last one you ran)."""

    def __init__(self, parent=None, last_seen: str | None = None, everything: bool = False):
        super().__init__(parent)
        self.setWindowTitle("What's new in FrameMedic")
        self.resize(680, 560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 12)
        t = QLabel(f"What's new in FrameMedic {__version__}")
        t.setObjectName("pageTitle")
        lay.addWidget(t)
        secs = whatsnew.sections() if everything else whatsnew.notes_since(last_seen)
        if last_seen and not everything and len(secs) > 1:
            sub = QLabel(f"Everything since {last_seen}, the version you used before.")
            sub.setObjectName("muted")
            lay.addWidget(sub)
        b = QTextBrowser()
        b.setOpenExternalLinks(False)
        b.setOpenLinks(False)
        b.anchorClicked.connect(updater.open_link)       # only this project's own pages are opened
        b.setMarkdown(whatsnew.as_markdown(secs))
        lay.addWidget(b, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        ok = QPushButton("Got it")
        ok.setObjectName("primary")
        ok.clicked.connect(self.accept)
        row.addWidget(ok)
        lay.addLayout(row)


class VersionsDialog(QDialog):
    """Pick a published version (earlier ones included) and install it with the usual verified download."""

    def __init__(self, parent=None, open_installer=None):
        super().__init__(parent)
        self.open_installer = open_installer        # callable(info): runs the install with chosen=True
        self.setWindowTitle("Install another version")
        self.resize(760, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 12)
        t = QLabel("Install another version")
        t.setObjectName("pageTitle")
        lay.addWidget(t)
        self.note = QLabel(f"You have {__version__}. Going back keeps your settings and results; features and "
                           "fixes added since that version aren't there.")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.setMinimumWidth(200)
        self.notes = QTextBrowser()
        self.notes.setOpenExternalLinks(False)
        self.notes.setOpenLinks(False)
        self.notes.anchorClicked.connect(updater.open_link)
        split.addWidget(self.list)
        split.addWidget(self.notes)
        split.setStretchFactor(1, 1)
        lay.addWidget(split, 1)
        row = QHBoxLayout()
        self.status = QLabel("Loading the list of versions...")
        self.status.setObjectName("muted")
        row.addWidget(self.status, 1)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        self.install_btn = QPushButton("Install this version")
        self.install_btn.setObjectName("primary")
        self.install_btn.setEnabled(False)
        self.install_btn.clicked.connect(self.install)
        row.addWidget(close)
        row.addWidget(self.install_btn)
        lay.addLayout(row)
        self.list.currentItemChanged.connect(self._show)
        run_job(self, updater.releases, key="releases", on_done=self._loaded,
                on_fail=lambda e: self.status.setText(f"Couldn't get the list: {e}"))

    def _loaded(self, rels):
        self.status.setText("")
        need_setup = bool(updater.install_dir())
        for r in rels:
            if need_setup and not r.get("setup_url"):
                continue                     # an installed copy needs that version's installer
            if not need_setup and updater.parse_version(r["version"]) < updater.parse_version(updater.KEYS_APART_FROM):
                continue                     # a portable copy: never one that can't keep saved keys apart
            label = r["version"] + ("  (beta)" if r.get("prerelease") else "") + \
                ("  \u2190 you have this" if r["version"] == __version__ else "")
            it = QListWidgetItem(label)
            it.setData(Qt.UserRole, r)
            self.list.addItem(it)
        if not self.list.count():
            self.status.setText("No other versions are available.")
        else:
            self.list.setCurrentRow(0)

    def _show(self, cur, _prev=None):
        r = cur.data(Qt.UserRole) if cur else None
        self.install_btn.setEnabled(bool(r) and r["version"] != __version__)
        if r:
            date = (r.get("published") or "")[:10]
            self.notes.setMarkdown(f"## {r['version']}" + (f" ({date})" if date else "") + "\n\n" +
                                   (r.get("notes") or "No release notes."))

    def install(self):
        r = self.list.currentItem().data(Qt.UserRole)
        older = not updater.is_newer(r["version"])
        if older and not confirm(self, "Go back to an earlier version",
                                 f"Install FrameMedic {r['version']} in place of {__version__}? Your settings and "
                                 "results are kept, but FrameMedic switches to Report only first: older versions "
                                 "don't know the newer safety rules or scan-only folders. Turn Auto-replace back "
                                 "on yourself if you want it. Versions before 0.3.0 can't read the API keys saved "
                                 f"since, so enter them again there. {__version__} won't be offered as an update "
                                 "again; a newer version will.", "Continue"):
            return
        self.accept()
        if self.open_installer:
            self.open_installer(r)

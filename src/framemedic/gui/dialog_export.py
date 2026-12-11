"""Export logs: a zip to attach when asking for help, de-identified unless you choose otherwise."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QDialog, QDialogButtonBox, QLabel, QRadioButton, QVBoxLayout)

from .widgets import error
from .shell import show_in_folder


class ExportLogsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Export logs")
        self.setMinimumWidth(520)
        self.saved = ""
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        intro = QLabel("Saves a zip of FrameMedic's logs, a summary of your setup and your settings to your "
                       "Downloads folder, to attach when you ask for help. Nothing is sent anywhere.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.deid = QRadioButton("De-identified (recommended for sharing)")
        self.full = QRadioButton("Complete")
        self.deid.setChecked(True)
        group = QButtonGroup(self)
        for i, (rb, text) in enumerate((
                (self.deid, "File and folder names, server addresses, connection, site and media titles, your "
                            "Windows user and computer names, email and IP addresses are replaced by placeholders "
                            "such as <folder 3>. Meant for sharing, for example on a GitHub issue: have a "
                            "look before you post it, since a name FrameMedic didn't recognise could be left."),
                (self.full, "The logs as written, including your file names and server addresses. Only for "
                            "someone you trust."))):
            group.addButton(rb, i)
            lay.addWidget(rb)
            note = QLabel(text)
            note.setWordWrap(True)
            note.setTextFormat(Qt.PlainText)
            note.setObjectName("muted")
            note.setContentsMargins(24, 0, 0, 4)
            lay.addWidget(note)
        keys = QLabel("API keys and tokens are removed from both.")
        keys.setObjectName("muted")
        lay.addWidget(keys)
        bb = QDialogButtonBox()
        self.export_btn = bb.addButton("Export", QDialogButtonBox.AcceptRole)
        bb.addButton(QDialogButtonBox.Cancel)
        bb.accepted.connect(self.export)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def export(self):
        from .. import diagnostics
        from .worker import run_job
        self.export_btn.setEnabled(False)
        self.export_btn.setText("Exporting...")

        def done(path):
            self.saved = path
            self._saved(path)

        def failed(e):
            self.export_btn.setEnabled(True)
            self.export_btn.setText("Export")
            error(self, "Export logs", f"The logs couldn't be exported: {e}")
        owner = self.parent() or self            # one export at a time, even if this window is closed and reopened
        deidentified = self.deid.isChecked()     # chosen now: changing it during the export changes nothing
        self._kind = deidentified
        if run_job(owner, lambda: diagnostics.export(deidentified=deidentified), on_done=done,
                   on_fail=failed, key="export-logs") is None:
            self.export_btn.setText("Export")
            self.export_btn.setEnabled(True)
            error(self, "Export logs", "An export is already running; its file appears in Downloads when it's done.")

    def _saved(self, path: str):
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox(QMessageBox.Information, "Export logs",
                          f"Saved to {path}\n\n" + ("Have a look before you share it: a name FrameMedic didn't "
                                                    "recognise could still be in it." if getattr(self, "_kind", True)
                                                    else "It includes your file names and server addresses."),
                          parent=self)
        show = box.addButton("Show in folder", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Close)
        box.exec()
        if box.clickedButton() is show:
            show_in_folder(path)           # Explorer looks; the window doesn't wait on a slow drive
        self.accept()

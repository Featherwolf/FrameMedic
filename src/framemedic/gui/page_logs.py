from __future__ import annotations

import os

from PySide6.QtGui import QFont, QTextCursor
from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from .. import APP_NAME, __version__, paths
from .widgets import page_header
from .shell import open_path


class LogsPage(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 16)
        lay.addWidget(page_header("Activity log", f"{APP_NAME} {__version__}  ·  data folder: {paths.home()}"))
        self.t = QPlainTextEdit()
        self.t.setPlaceholderText("Nothing logged yet. Each run, replacement and check is recorded here.")
        self.t.setReadOnly(True)
        self.t.setMaximumBlockCount(5000)
        f = QFont("Cascadia Mono")
        f.setStyleHint(QFont.Monospace)
        f.setPointSize(9)
        self.t.setFont(f)
        lay.addWidget(self.t, 1)
        row = QHBoxLayout()
        for text, fn in (("Reload", self.reload), ("Export logs...", self.export_logs),
                         ("Open log folder", lambda: open_path(paths.log_dir())),
                         ("Open data folder", lambda: open_path(paths.home()))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)

    def export_logs(self):
        from .dialog_export import ExportLogsDialog
        ExportLogsDialog(self).exec()

    def reload(self):
        p = os.path.join(paths.log_dir(), "activity.log")
        if not os.path.exists(p):                                    # before 0.3.0-beta.15
            p = os.path.join(paths.log_dir(), "framemedic.log")
        if not os.path.exists(p):
            self.t.setPlainText("No log yet.")
            return
        with open(p, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-3000:]
        self.t.setPlainText("".join(lines))
        self.t.moveCursor(QTextCursor.End)

    def append(self, level: str, msg: str):
        self.t.appendPlainText(msg)

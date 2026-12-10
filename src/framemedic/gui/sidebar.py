"""The sidebar's at-a-glance status: one item per row, grouped by type (the run; each connection with its
library folders under it; each drive), every row with a coloured dot. Problems, warnings and tips are
dashboard notices, not sidebar items."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout


def dot(color: str) -> str:
    return f"<span style='color:{color}'>●</span>"


class StatusBlock(QFrame):
    """Rows: ("header", text) or ("item", text, colour, tooltip, indent)."""

    TEXT_W = 148          # room for a row's text next to its dot in the sidebar

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sideStatus")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(12, 6, 8, 6)
        self.lay.setSpacing(1)
        self._rows: list = []

    def set_rows(self, rows: list[tuple]):
        if rows == self._rows:
            return
        self._rows = list(rows)
        while self.lay.count():
            w = self.lay.takeAt(0).widget()
            if w:
                w.hide()
                w.deleteLater()
        for i, r in enumerate(rows):
            if r[0] == "header":
                lb = QLabel(r[1])
                lb.setObjectName("sideHeader")
                if i:
                    lb.setContentsMargins(0, 6, 0, 0)
                self.lay.addWidget(lb)
                continue
            _, text, color, tip, indent = r
            lb = QLabel()
            lb.setObjectName("sideLine")
            lb.setTextFormat(Qt.RichText)
            fm = QFontMetrics(lb.font())
            short = fm.elidedText(text, Qt.ElideMiddle, self.TEXT_W - 14 * indent)
            safe = short.replace("&", "&amp;").replace("<", "&lt;")
            lb.setText(f"{'&nbsp;' * 4 * indent}{dot(color)}&nbsp; {safe}")
            lb.setToolTip(tip or text)
            self.lay.addWidget(lb)

    def lines(self) -> list[str]:
        """The rows as plain text (for tests)."""
        return [r[1] for r in self._rows]

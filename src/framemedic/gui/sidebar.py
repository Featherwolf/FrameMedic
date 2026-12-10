"""The sidebar's at-a-glance status: three short lines with coloured dots (the run, the connections, the
drives). Problems, warnings and tips are dashboard notices, not sidebar items."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout


def dot(color: str) -> str:
    return f"<span style='color:{color}'>●</span>"


class StatusBlock(QFrame):
    """Three short lines: the run, the connections, the drives."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sideStatus")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(3)
        self.lines = []
        for _ in range(3):
            lb = QLabel("")
            lb.setObjectName("sideLine")
            lb.setTextFormat(Qt.RichText)
            lb.setWordWrap(True)
            lay.addWidget(lb)
            self.lines.append(lb)

    def set_lines(self, lines: list[tuple[str, str]]):
        """[(html, tooltip)]"""
        for lb, (html, tip) in zip(self.lines, lines + [("", "")] * 3):
            lb.setText(html)
            lb.setToolTip(tip)
            lb.setVisible(bool(html))

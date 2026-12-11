"""The sidebar's at-a-glance status, grouped: the run; the connections (each with its library folders);
the drives. Collapsed, a group shows one coloured bubble per connection or drive (green: fine, yellow: needs a
look, red: a problem, grey: not checked yet), with the name in the bubble's tooltip; the caret expands the
group into the full list with names. Problems, warnings and tips are dashboard notices, not sidebar items."""
from __future__ import annotations

import json
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

COLLAPSIBLE = ("Connections", "Drives")


def level_color(level: str) -> str:
    from . import theme
    t = theme.current
    st = t["status"]
    return {"ok": st["ok"], "warn": st["suspect"], "bad": st["corrupt"], "busy": t["accent"]}.get(
        level, st.get("pending", t["ink2"]))


def summary_level(level: str, children: list[str]) -> str:
    """One bubble for a connection and its folders: red if the connection fails, yellow if it works but a
    folder has a problem, grey while anything is unchecked, else green."""
    if level == "bad":
        return "bad"
    if any(c in ("bad", "warn") for c in children) or level == "warn":
        return "warn"
    if level == "unknown" or "unknown" in children:
        return "unknown"
    return level


class Bubble(QLabel):
    def __init__(self, level: str, size: int, tip: str = ""):
        super().__init__()
        self.level = level
        self.setFixedSize(size, size)
        self.setStyleSheet(f"background: {level_color(level)}; border-radius: {size // 2}px;")
        if tip:
            self.setToolTip(tip)


def _state_file() -> str:
    from .. import paths
    return os.path.join(paths.sub("state"), "sidebar.json")


def load_open() -> set[str]:
    try:
        with open(_state_file(), encoding="utf-8") as fh:
            v = json.load(fh).get("open", [])
        return {x for x in v if isinstance(x, str)}
    except (OSError, ValueError, AttributeError):
        return set()


def save_open(groups: set[str]) -> None:
    try:
        with open(_state_file(), "w", encoding="utf-8") as fh:
            json.dump({"open": sorted(groups)}, fh)
    except OSError:
        pass


class StatusBlock(QFrame):
    """Rows: ("header", text) or ("item", text, level, tooltip, indent). Levels: ok, warn, bad, unknown,
    busy, or note (a plain line such as "None yet", always shown with its text)."""

    BUBBLE = 13           # bubble size in pixels
    TEXT_W = 150          # room for a row's text next to its bubble
    PER_ROW = 8           # bubbles per line when a group is collapsed

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sideStatus")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(8, 6, 8, 6)
        self.lay.setSpacing(3)
        self._rows: list = []
        self.open = load_open()

    # ---- building
    def set_rows(self, rows: list[tuple], force: bool = False):
        if rows == self._rows and not force:
            return
        self._rows = list(rows)
        self._rebuild()

    def _groups(self):
        groups = []
        for r in self._rows:
            if r[0] == "header":
                groups.append({"title": r[1], "entries": []})
            elif groups:
                _, text, level, tip, indent = r
                if indent and groups[-1]["entries"]:
                    groups[-1]["entries"][-1]["children"].append((text, level, tip))
                else:
                    groups[-1]["entries"].append({"text": text, "level": level, "tip": tip or text, "children": []})
        return groups

    def _rebuild(self):
        while self.lay.count():
            item = self.lay.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.deleteLater()
        for i, g in enumerate(self._groups()):
            collapsible = g["title"] in COLLAPSIBLE
            is_open = g["title"] in self.open
            self.lay.addWidget(self._header(g["title"], collapsible, is_open, top=i > 0))
            notes = [e for e in g["entries"] if e["level"] == "note"]
            items = [e for e in g["entries"] if e["level"] != "note"]
            for e in notes:
                self.lay.addWidget(self._line(e["text"], "unknown", e["tip"], 0))
            if collapsible and not is_open:
                if items:
                    self.lay.addWidget(self._bubbles(items))
                continue
            for e in items:
                self.lay.addWidget(self._line(e["text"], e["level"], e["tip"], 0))
                for text, level, tip in e["children"]:
                    self.lay.addWidget(self._line(text, level, tip, 1))

    def _header(self, title: str, collapsible: bool, is_open: bool, top: bool) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 6 if top else 0, 0, 0)
        h.setSpacing(4)
        if collapsible:
            b = QToolButton()
            b.setObjectName("sideCaret")
            b.setArrowType(Qt.DownArrow if is_open else Qt.RightArrow)
            b.setFixedSize(16, 16)
            b.setToolTip(("Show less" if is_open else "Show all") + f" ({title.lower()})")
            b.setAutoRaise(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, t=title: self.toggle(t))
            h.addWidget(b)
        else:
            h.addSpacing(20)
        lb = QLabel(title)
        lb.setObjectName("sideHeader")
        if collapsible:
            lb.setCursor(Qt.PointingHandCursor)
            lb.mousePressEvent = lambda _e, t=title: self.toggle(t)
        h.addWidget(lb)
        h.addStretch(1)
        return w

    def _bubbles(self, entries: list[dict]) -> QWidget:
        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(24, 2, 0, 2)
        grid.setHorizontalSpacing(7)
        grid.setVerticalSpacing(7)
        for i, e in enumerate(entries):
            kids = [c[1] for c in e["children"]]
            lvl = summary_level(e["level"], kids)
            tip = e["tip"] + "".join(f"\n    {c[2]}" for c in e["children"])
            grid.addWidget(Bubble(lvl, self.BUBBLE, tip), i // self.PER_ROW, i % self.PER_ROW)
        grid.setColumnStretch(self.PER_ROW, 1)
        return w

    def _line(self, text: str, level: str, tip: str, indent: int) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(24 + 16 * indent, 0, 0, 0)
        h.setSpacing(7)
        h.addWidget(Bubble(level, self.BUBBLE - 2 * indent), 0, Qt.AlignVCenter)
        lb = QLabel()
        lb.setObjectName("sideLine")
        fm = QFontMetrics(lb.font())
        lb.setText(fm.elidedText(text, Qt.ElideMiddle, self.TEXT_W - 16 * indent))
        lb.setToolTip(tip or text)
        h.addWidget(lb, 1)
        return w

    # ---- interaction
    def toggle(self, title: str):
        self.open ^= {title}
        save_open(self.open)
        self._rebuild()

    # ---- for tests
    def lines(self) -> list[str]:
        """Every row as plain text (whether its group is open or not)."""
        return [r[1] for r in self._rows]

    def bubble_levels(self, title: str) -> list[str]:
        """The levels of the bubbles a collapsed group shows."""
        g = next((g for g in self._groups() if g["title"] == title), None)
        if not g:
            return []
        return [summary_level(e["level"], [c[1] for c in e["children"]]) for e in g["entries"]
                if e["level"] != "note"]

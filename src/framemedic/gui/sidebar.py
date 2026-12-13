"""The sidebar's at-a-glance status, grouped: the run; the connections (each with its library folders);
the drives. Collapsed, a group shows one coloured bubble per connection or drive (green: fine, yellow: needs a
look, red: a problem, grey: not checked yet), with the name in the bubble's tooltip; the caret expands the
group into the full list with names. Problems, warnings and tips are dashboard notices, not sidebar items."""
from __future__ import annotations

import json
import os

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QScrollArea, QSizePolicy,
                               QToolButton, QVBoxLayout, QWidget)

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


class ElidedLabel(QLabel):
    """One line of text that never runs past its own edge: shortened with "..." to the room it actually has
    (in its own, styled font), the whole text in its tooltip. Until it has been laid out it holds the whole text."""

    def __init__(self, text: str, mode=Qt.ElideMiddle):
        super().__init__()
        self.setTextFormat(Qt.PlainText)       # (never HTML: a name can come from a server)
        self.setText(text)
        self._full, self._mode = text, mode
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)     # takes the room it's given
        self.setMinimumWidth(1)

    def full_text(self) -> str:
        return self._full

    def _elide(self):
        w = self.contentsRect().width()
        if w > 0:
            t = self.fontMetrics().elidedText(self._full, self._mode, w)
            if t != self.text():
                super().setText(t)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() in (e.Type.FontChange, e.Type.StyleChange):
            self._elide()


class Bubble(QLabel):
    def __init__(self, level: str, size: int, tip: str = ""):
        super().__init__()
        self.level = level
        self.setFixedSize(size, size)
        self.setStyleSheet(f"background: {level_color(level)}; border-radius: {size // 2}px;")
        if tip:
            from .widgets import plain_tip
            self.setToolTip(plain_tip(tip))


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
    GAP = 7               # between bubbles
    INDENT = 24           # left of a group's rows (under its caret)
    PER_ROW = 7           # bubbles per line when a group is collapsed, until its real width is known

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sideStatus")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(8, 6, 8, 6)
        self.lay.setSpacing(3)
        self._rows: list = []
        self._per_row = 0             # bubbles per line the collapsed groups were built with
        self.open = load_open()

    def per_row(self) -> int:
        """As many bubbles per line as fit the block's actual width (the sidebar's scroll bar takes some)."""
        m = self.lay.contentsMargins()
        w = self.contentsRect().width() - m.left() - m.right() - self.INDENT
        if w <= 0:
            return self.PER_ROW
        return max(1, (w + self.GAP) // (self.BUBBLE + self.GAP))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self._per_row and self.per_row() != self._per_row:
            self._rebuild()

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
        self._per_row = 0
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
            for e in items:       # (the scan's own lines wrap; names and folders are shortened, whole in the tooltip)
                self.lay.addWidget(self._line(e["text"], e["level"], e["tip"], 0, wrap=not collapsible))
                for text, level, tip in e["children"]:
                    self.lay.addWidget(self._line(text, level, tip, 1))
        self.updateGeometry()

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
        grid.setContentsMargins(self.INDENT, 2, 0, 2)
        grid.setHorizontalSpacing(self.GAP)
        grid.setVerticalSpacing(self.GAP)
        n = self._per_row = self.per_row()
        for i, e in enumerate(entries):
            kids = [c[1] for c in e["children"]]
            lvl = summary_level(e["level"], kids)
            tip = e["tip"] + "".join(f"\n    {c[2]}" for c in e["children"])
            grid.addWidget(Bubble(lvl, self.BUBBLE, tip), i // n, i % n)
        grid.setColumnStretch(n, 1)
        return w

    def _line(self, text: str, level: str, tip: str, indent: int, wrap: bool = False) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(self.INDENT + 16 * indent, 0, 0, 0)
        h.setSpacing(self.GAP)
        h.addWidget(Bubble(level, self.BUBBLE - 2 * indent), 0, Qt.AlignTop if wrap else Qt.AlignVCenter)
        from .widgets import plain_tip
        if wrap:
            lb = QLabel()
            lb.setTextFormat(Qt.PlainText)     # (never HTML: a name can come from a server)
            lb.setText(text)
            lb.setWordWrap(True)
            lb.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        else:
            lb = ElidedLabel(text)
        lb.setObjectName("sideLine")
        lb.setToolTip(plain_tip(tip or text))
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


class FitScroll(QScrollArea):
    """Holds the status block: as tall as its content when there's room, scrolling when there isn't, so the
    page list above it is never squeezed. Never scrolls sideways (lines shorten or wrap instead)."""

    MIN_H = 26            # about one line: a short window keeps its size when Stop appears

    def __init__(self, inner: QWidget):
        super().__init__()
        self.setObjectName("sideScroll")
        self.setWidget(inner)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.setFocusPolicy(Qt.NoFocus)          # (no Tab stop: the wheel scrolls it)
        inner.installEventFilter(self)

    def eventFilter(self, obj, e):
        if e.type() == QEvent.LayoutRequest:
            self.updateGeometry()
        return super().eventFilter(obj, e)       # (QScrollArea's own handling of its widget)

    def _content_h(self) -> int:
        w = self.widget()
        vw = self.viewport().width()
        h = w.heightForWidth(vw) if vw > 0 and w.hasHeightForWidth() else -1
        return h if h > 0 else w.sizeHint().height()

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), self._content_h() + 2 * self.frameWidth())

    def minimumSizeHint(self) -> QSize:
        return QSize(super().minimumSizeHint().width(), min(self.sizeHint().height(), self.MIN_H))


class NavList(QListWidget):
    """The page list: exactly as tall as its pages, never squeezed (the status block below scrolls instead)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._overhead = None          # its height outside the rows (padding, frame), measured once laid out
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def _content_h(self) -> int:
        rows = sum(max(self.sizeHintForRow(i), 0) for i in range(self.count()))
        if self._overhead is None:
            m = self.contentsMargins()
            return rows + m.top() + m.bottom() + 2 * self.frameWidth() + 2
        return rows + self._overhead

    def resizeEvent(self, e):
        super().resizeEvent(e)
        vh = self.viewport().height()
        if vh > 0 and self.height() - vh + 2 != self._overhead:
            self._overhead = self.height() - vh + 2
            self.updateGeometry()

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), self._content_h())

    def minimumSizeHint(self) -> QSize:
        return QSize(super().minimumSizeHint().width(), self._content_h())

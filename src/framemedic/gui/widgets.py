"""Small shared widgets."""
from __future__ import annotations

import html

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QPainter
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
                               QStyledItemDelegate, QToolTip, QVBoxLayout, QWidget)

ERROR_ROLE = Qt.UserRole + 41     # sidebar rows: list of reasons; non-empty draws the red "!"


class Card(QFrame):
    def __init__(self, title: str = "", subtitle: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(16, 14, 16, 14)
        self.lay.setSpacing(8)
        if title:
            head = QHBoxLayout()
            col = QVBoxLayout()
            col.setSpacing(0)
            lt = QLabel(title)
            lt.setObjectName("cardTitle")
            col.addWidget(lt)
            if subtitle:
                ls = QLabel(subtitle)
                ls.setObjectName("muted")
                ls.setWordWrap(True)
                col.addWidget(ls)
            head.addLayout(col, 1)
            self.head = head
            self.lay.addLayout(head)

    def add(self, w, stretch=0):
        self.lay.addWidget(w, stretch)
        return w


class StatTile(QFrame):
    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(0)
        self.l = QLabel(label)
        self.l.setObjectName("tileLabel")
        self.v = QLabel("-")
        self.v.setObjectName("tileValue")
        self.s = QLabel("")
        self.s.setObjectName("tileLabel")
        self.s.setWordWrap(True)          # long subtitles wrap instead of widening the whole column
        for w in (self.l, self.v, self.s):
            lay.addWidget(w)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setMinimumWidth(10)

    def set(self, value: str, sub: str = ""):
        self.v.setText(value)
        self.s.setText(sub)


def page_scroll(inner: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.NoFrame)
    sa.setWidget(inner)
    return sa


def page_header(title: str, subtitle: str = "") -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 6)
    lay.setSpacing(2)
    t = QLabel(title)
    t.setObjectName("pageTitle")
    lay.addWidget(t)
    if subtitle:
        s = QLabel(subtitle)
        s.setObjectName("muted")
        s.setWordWrap(True)
        lay.addWidget(s)
    return w


def banner(text: str, kind: str = "warn", rich: bool = False) -> QLabel:
    lb = QLabel(text)
    lb.setObjectName({"warn": "bannerWarn", "err": "bannerErr", "info": "bannerInfo"}.get(kind, "bannerWarn"))
    lb.setWordWrap(True)
    if rich:
        lb.setTextFormat(Qt.RichText)
        lb.setOpenExternalLinks(True)
        lb.setTextInteractionFlags(Qt.TextBrowserInteraction)
    else:
        lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lb


class InfoHint(QLabel):
    """A small (i) that shows an explanation when pointed at or clicked, instead of a line of text."""

    def __init__(self, text: str, parent=None):
        super().__init__("i", parent)
        self.setObjectName("infoHint")
        self.setFixedSize(17, 17)
        self.setAlignment(Qt.AlignCenter)
        self.setCursor(Qt.PointingHandCursor)
        self.set_text(text)

    def set_text(self, text: str):
        self._tip = "<qt>" + html.escape(text).replace("\n", "<br>") + "</qt>"
        self.setToolTip(self._tip)

    def enterEvent(self, e):
        QToolTip.showText(QCursor.pos(), self._tip, self)
        super().enterEvent(e)

    def mousePressEvent(self, e):
        QToolTip.showText(QCursor.pos(), self._tip, self)


def alert_row(text: str, buttons=(), kind: str = "err") -> QWidget:
    """A banner with buttons on its right, e.g. [("Try again", fn), ("Open Connections", fn)]."""
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.addWidget(banner(text, kind), 1)
    for i, (label, fn) in enumerate(buttons):
        b = QPushButton(label)
        if i == 0:
            b.setObjectName("primary")
        b.clicked.connect(lambda _=False, f=fn: f())
        h.addWidget(b, 0, Qt.AlignTop)
    return w


class NavDelegate(QStyledItemDelegate):
    """Sidebar rows with a red "!" badge on the right when the page has something to fix."""

    def __init__(self, color_fn, parent=None):
        super().__init__(parent)
        self.color_fn = color_fn

    def paint(self, painter: QPainter, option, index):
        super().paint(painter, option, index)
        if not index.data(ERROR_ROLE):
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        d = 16
        r = QRect(option.rect.right() - d - 10, option.rect.center().y() - d // 2, d, d)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(self.color_fn()))
        painter.drawEllipse(r)
        f = QFont(option.font)
        f.setBold(True)
        f.setPointSizeF(max(7.0, f.pointSizeF() * 0.85))
        painter.setFont(f)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(r, Qt.AlignCenter, "!")
        painter.restore()


def confirm(parent, title: str, text: str, ok: str = "Continue") -> bool:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle(title)
    box.setText(text)
    b_ok = box.addButton(ok, QMessageBox.AcceptRole)
    box.addButton("Cancel", QMessageBox.RejectRole)
    box.exec()
    return box.clickedButton() is b_ok


def info(parent, title: str, text: str):
    QMessageBox.information(parent, title, text)


def error(parent, title: str, text: str):
    QMessageBox.critical(parent, title, text)

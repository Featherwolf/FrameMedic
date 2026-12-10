"""Small shared widgets."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMessageBox, QScrollArea, QSizePolicy, QVBoxLayout,
                               QWidget)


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
        for w in (self.l, self.v, self.s):
            lay.addWidget(w)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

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

"""Small shared widgets."""
from __future__ import annotations

import html

from PySide6.QtCore import QEvent, QObject, QRect, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QFrame, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QScrollArea, QSizePolicy, QStyledItemDelegate, QToolTip, QVBoxLayout, QWidget)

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


class WheelGuard(QObject):
    """Number fields, drop-downs and time fields ignore the mouse wheel until you click into them, and the
    Settings tab bar ignores it entirely; the page scrolls instead. Focus alone isn't enough: a field can
    end up focused without being clicked (Tab, a dialog opening), and the wheel must not change it then."""

    ARMED = "fm_wheel_armed"

    def __init__(self, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QAbstractSpinBox, QComboBox, QTabBar
        self.fields = (QAbstractSpinBox, QComboBox)
        self.tabbar = QTabBar

    def field_of(self, obj):
        """The spin box / drop-down that obj is (or is part of, e.g. its text box); stops at a window, so an
        open drop-down list, which is a window of its own, scrolls normally."""
        w = obj
        while w is not None and isinstance(w, QWidget):
            if isinstance(w, self.fields):
                return w
            if w.isWindow():
                return None
            w = w.parentWidget()
        return None

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t not in (QEvent.Wheel, QEvent.MouseButtonPress, QEvent.FocusOut, QEvent.Polish):
            return False
        import shiboken6
        if not shiboken6.isValid(obj):          # an object on its way out (e.g. while the app closes)
            return False
        if t == QEvent.Wheel:
            if isinstance(obj, self.tabbar):
                ev.ignore()
                return True
            f = self.field_of(obj)
            if f is not None and not f.property(self.ARMED):
                ev.ignore()                     # not taken here: Qt passes it on to the page, which scrolls
                return True
        elif t == QEvent.MouseButtonPress:
            f = self.field_of(obj)
            if f is not None:
                f.setProperty(self.ARMED, True)
        elif t == QEvent.FocusOut:
            f = self.field_of(obj)
            if f is not None and ev.reason() != Qt.PopupFocusReason and not f.hasFocus():
                f.setProperty(self.ARMED, False)
        elif t == QEvent.Polish and isinstance(obj, self.fields) and obj.focusPolicy() == Qt.WheelFocus:
            obj.setFocusPolicy(Qt.StrongFocus)  # the wheel alone must not focus them either
        return False


def install_wheel_guard(app) -> None:
    if not getattr(app, "_wheel_guard", None):
        app._wheel_guard = WheelGuard(app)
        app.installEventFilter(app._wheel_guard)

        def remove():
            """Detach before shutdown: widgets torn down at exit must not reach Python code."""
            g = getattr(app, "_wheel_guard", None)
            if g is not None:
                try:
                    app.removeEventFilter(g)
                except RuntimeError:
                    pass
                app._wheel_guard = None
        import atexit
        atexit.register(remove)
        app.aboutToQuit.connect(remove)


class ClickLabel(QLabel):
    """A form label that toggles its checkbox when clicked, like the checkbox's own text would."""

    def __init__(self, text: str, buddy: QAbstractButton):
        super().__init__(text)
        self._buddy = buddy
        self.setCursor(Qt.PointingHandCursor)
        buddy.setAccessibleName(text)

    def mousePressEvent(self, e):
        if self._buddy.isEnabled():
            self._buddy.click()


class FormCard(Card):
    """A card holding a two-column form: labels on the left in a fixed-width column, controls on the right
    (each followed by an optional (i) hint). Every form in the app uses it, so they all line up the same way."""

    ROW_H = 34

    def __init__(self, title: str = "", subtitle: str = "", label_width: int = 280, parent=None):
        super().__init__(title, subtitle, parent)
        self.label_width = label_width
        self.grid = QGridLayout()
        self.grid.setColumnMinimumWidth(0, label_width)
        self.grid.setColumnStretch(2, 1)
        self.grid.setHorizontalSpacing(16)
        self.grid.setVerticalSpacing(4)
        if title:
            self.lay.addSpacing(4)
        self.lay.addLayout(self.grid)
        self.rows = 0

    def _label(self, label, top: bool = False):
        lb = label if isinstance(label, QLabel) else QLabel(label or "")
        lb.setWordWrap(True)
        lb.setFixedWidth(self.label_width)
        self.grid.addWidget(lb, self.rows, 0, Qt.AlignTop if top else Qt.AlignVCenter)
        return lb

    def _field(self, field, hint: str = "", expand: bool = False):
        box = QHBoxLayout()
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        if isinstance(field, QWidget):
            box.addWidget(field, 1 if expand else 0)
        else:
            box.addLayout(field, 1 if expand else 0)
        if hint:
            box.addWidget(InfoHint(hint), 0, Qt.AlignVCenter)
        if not expand:
            box.addStretch(1)
        self.grid.addLayout(box, self.rows, 1, 1, 2)
        self.grid.setRowMinimumHeight(self.rows, self.ROW_H)
        self.rows += 1
        return box

    def add(self, label, field, hint: str = "", expand: bool = False, top: bool = False):
        """label | field (i)"""
        self._label(label, top)
        return self._field(field, hint, expand)

    def add_check(self, label: str, check: QAbstractButton, hint: str = ""):
        """label | [x] (i): the label toggles the box, so every checkbox lines up with the other controls."""
        check.setText("")
        self._label(ClickLabel(label, check))
        return self._field(check, hint)

    def add_choices(self, label: str, buttons_and_hints):
        """label | first radio button (i), then one row per further choice, all in the control column."""
        for i, (b, hint) in enumerate(buttons_and_hints):
            self.add(label if i == 0 else "", b, hint)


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
        self._end = lay.addStretch(1)          # taller tiles in a row keep their text at the top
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
        lb.setTextFormat(Qt.PlainText)           # (never HTML: a name can come from a server or a drive)
        lb.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return lb


def swatch(colour: str) -> QIcon:
    """A status colour for a list, the same in a selected row (where Qt would tint it)."""
    pm = QPixmap(16, 16)
    pm.fill(QColor(colour))
    icon = QIcon()
    for mode in (QIcon.Normal, QIcon.Selected):
        icon.addPixmap(pm, mode)
    return icon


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


def confirm(parent, title: str, text: str, ok: str = "Continue", plain: bool = False) -> bool:
    """plain: show the text exactly as text (for anything that came from outside FrameMedic)."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle(title)
    if plain:
        box.setTextFormat(Qt.PlainText)
    box.setText(text)
    b_ok = box.addButton(ok, QMessageBox.AcceptRole)
    box.addButton("Cancel", QMessageBox.RejectRole)
    box.exec()
    return box.clickedButton() is b_ok


def choose(parent, title: str, text: str, options: list[str], plain: bool = False) -> int | None:
    """Ask with several answers; returns the index of the one picked, or None for Cancel / closing the box.
    plain: show the text exactly as text (for anything that came from outside FrameMedic)."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Information if plain else QMessageBox.Warning)
    box.setWindowTitle(title)
    if plain:
        box.setTextFormat(Qt.PlainText)
    box.setText(text)
    buttons = [box.addButton(o, QMessageBox.AcceptRole) for o in options]
    cancel = box.addButton("Close" if plain and not options else "Cancel", QMessageBox.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    clicked = box.clickedButton()
    return buttons.index(clicked) if clicked in buttons else None


def info(parent, title: str, text: str):
    QMessageBox.information(parent, title, text)


def error(parent, title: str, text: str):
    QMessageBox.critical(parent, title, text)


def error_with_action(parent, title: str, text: str, action: str) -> bool:
    """An error with a button that goes where it's fixed (e.g. "Open Tools"); True if that was pressed."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Critical)
    box.setWindowTitle(title)
    box.setText(text)
    go = box.addButton(action, QMessageBox.AcceptRole)
    box.addButton("Close", QMessageBox.RejectRole)
    box.exec()
    return box.clickedButton() is go


def plain_tip(text) -> str:
    """A tooltip that shows text exactly as it is. Qt guesses whether a tooltip is HTML, and HTML can load
    images from a path, so text that came from a server (a title) is escaped and wrapped."""
    import html
    return f"<p>{html.escape(str(text))}</p>" if text else ""

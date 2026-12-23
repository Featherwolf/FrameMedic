"""Shared table behaviour: visible column dividers, columns the user can drag to any width (double-click a
divider to fit it), widths remembered per table, and a header menu to fit or reset them."""
from __future__ import annotations

import json
import os

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QMenu, QTableView

from .. import paths

MAX_AUTO_WIDTH = 420      # an automatic fit never makes one column wider than this; dragging can
FIT_PADDING = 14          # breathing room after fitting a column to its contents
LAST_WIDTH = 300          # what the last column should get before another gives way (see gives)


def _store_path() -> str:
    return os.path.join(paths.sub("state"), "ui.json")


def _load_all() -> dict:
    try:
        with open(_store_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def saved_widths(key: str) -> list[int] | None:
    w = _load_all().get("table_widths", {}).get(key)
    return [int(x) for x in w] if isinstance(w, list) and all(isinstance(x, (int, float)) for x in w) else None


def save_widths(key: str, widths: list[int] | None) -> None:
    data = _load_all()
    tw = data.setdefault("table_widths", {})
    if widths:
        tw[key] = widths
    else:
        tw.pop(key, None)
    try:
        with open(_store_path(), "w", encoding="utf-8") as f:
            json.dump(data, f)
    except OSError:
        pass


class ColumnWidths(QObject):
    """Attached to one table (see setup_table)."""

    def __init__(self, view: QTableView, key: str, defaults: dict[int, int] | None = None, gives: int | None = None):
        super().__init__(view)
        # the table keeps this object alive (view._column_widths); this keeps only a weak link back, so the
        # pair isn't a reference cycle that Python's garbage collector frees on some other thread
        import weakref
        self._view = weakref.ref(view)
        self.key, self.defaults = key, defaults or {}
        self.gives = gives              # the column an automatic fit makes narrower when the last has too little room
        self.h = view.horizontalHeader()
        self._user = False              # True while the user drags a divider
        self._save_timer = QTimer(self, singleShot=True, interval=400, timeout=self._save)
        self.h.sectionResized.connect(self._resized)
        self.h.sectionHandleDoubleClicked.connect(self._fit_one)
        self.h.viewport().installEventFilter(self)
        self.h.setContextMenuPolicy(Qt.CustomContextMenu)
        self.h.customContextMenuRequested.connect(self._menu)
        self.restore()

    # the user's own widths win; otherwise the table's defaults, or a fit to the contents
    @property
    def view(self):
        return self._view()

    def restore(self):
        w = saved_widths(self.key)
        n = self.h.count()
        if w and len(w) == n:
            for i, px in enumerate(w[:-1]):         # the last column fills whatever room is left
                self.view.setColumnWidth(i, max(self.h.minimumSectionSize(), px))
            return True
        for i, px in self.defaults.items():
            if i < n:
                self.view.setColumnWidth(i, px)
        return False

    def fit(self, force: bool = False):
        """Fit columns to their contents (capped), unless the user has set widths themselves."""
        if self.view is None:           # the table is gone (a closed dialog)
            return
        if not force and (saved_widths(self.key) or self.defaults):
            return
        n = self.h.count()
        for i in range(n - 1):
            self.view.resizeColumnToContents(i)
            self.view.setColumnWidth(i, min(MAX_AUTO_WIDTH, self.view.columnWidth(i) + FIT_PADDING))
        if self.gives is not None:
            left = self.view.viewport().width() - sum(self.view.columnWidth(i) for i in range(n - 1))
            wide = self.view.columnWidth(self.gives)
            self.view.setColumnWidth(self.gives, min(wide, max(160, wide - max(0, LAST_WIDTH - left))))

    def fit_soon(self):
        QTimer.singleShot(0, self.fit)

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            self._user = True
        elif t == QEvent.MouseButtonRelease:
            if self._user:
                self._save_timer.start()
            self._user = False
        return False

    def _resized(self, *_):
        if self._user:
            self._save_timer.start()

    def _fit_one(self, i: int):
        self.view.resizeColumnToContents(i)
        self.view.setColumnWidth(i, self.view.columnWidth(i) + FIT_PADDING)
        self._save_timer.start()

    def _save(self):
        save_widths(self.key, [self.view.columnWidth(i) for i in range(self.h.count())])

    def _menu(self, pos):
        m = QMenu(self.view)
        m.addAction("Fit all columns to their contents", self._fit_all)
        m.addAction("Reset column widths", self._reset)
        m.exec(self.h.mapToGlobal(pos))

    def _fit_all(self):
        self.fit(force=True)
        self._save()

    def _reset(self):
        save_widths(self.key, None)
        if not self.restore():
            self.fit(force=True)


def setup_table(view: QTableView, key: str, defaults: dict[int, int] | None = None,
                select_rows: bool = True, editable: bool = False, gives: int | None = None) -> ColumnWidths:
    """Visible dividers between columns, drag-to-resize columns (double-click a divider to fit it), widths
    remembered under `key`, and a right-click header menu to fit or reset them. Call `fit()` on the returned
    object after filling the table (it does nothing once the user has chosen widths). `gives` is the column that
    gets narrower when the last one has too little room."""
    view.setShowGrid(True)
    view.setGridStyle(Qt.SolidLine)
    view.setWordWrap(False)
    view.setTextElideMode(Qt.ElideRight)
    view.verticalHeader().hide()
    if not editable:
        view.setEditTriggers(QAbstractItemView.NoEditTriggers)
    if select_rows:
        view.setSelectionBehavior(QAbstractItemView.SelectRows)
    h = view.horizontalHeader()
    h.setSectionResizeMode(QHeaderView.Interactive)
    h.setStretchLastSection(True)
    h.setMinimumSectionSize(48)
    h.setHighlightSections(False)
    h.setToolTip("Drag a divider to change a column's width; double-click it to fit. Right-click for more.")
    cw = ColumnWidths(view, key, defaults, gives)
    view._column_widths = cw            # keep it alive with the table
    return cw

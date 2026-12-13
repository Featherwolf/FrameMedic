"""Background work for the GUI: scans and one-off jobs run off the UI thread."""
from __future__ import annotations

import logging
import traceback

from PySide6.QtCore import QObject, QThread, Signal

from .. import engine, settings as settings_mod


class ScanWorker(QThread):
    progress = Signal(str, int, int, str)   # phase, done, total, current item
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(self, report_only=False, minutes=None, sample=None, respect_hours=False, quick_only=False,
                 only=None, parent=None, paths=None):
        super().__init__(parent)
        self.paths = paths              # new downloads to check (a short run), or None for a scan
        self.report_only, self.minutes, self.sample = report_only, minutes, sample
        self.respect_hours = respect_hours
        self.quick_only = quick_only
        self.only = only
        self.ctx = None
        self.fail_page = None
        self._cancel_asked = False        # Stop pressed (kept for a Stop pressed before the run has its context)
        self._stop_now_asked = False

    def run(self):
        try:
            ctx = engine.Context(settings_mod.load())
            ctx.started_by = "auto" if self.paths else "window"     # (a short run of new downloads: automatic)
            ctx.progress = lambda ph, d, t, cur="": self.progress.emit(ph, d, t, cur)
            self.ctx = ctx
            if self._cancel_asked:
                ctx.cancel.set()
            if self._stop_now_asked:
                ctx.stop_now.set()
            if self.paths:
                st = engine.run_new_imports(self.ctx, self.paths)
            else:
                st = engine.run(self.ctx, report_only=self.report_only, minutes=self.minutes,
                                sample=self.sample, respect_hours=self.respect_hours, quick_only=self.quick_only,
                                only=self.only)
            self.finished_ok.emit(st)
        except engine.SetupError as e:
            self.fail_page = getattr(e, "page", None)       # where it's fixed: the window offers to go there
            self.failed.emit(str(e))
        except Exception as e:
            engine.log.exception("scan failed")
            self.failed.emit(f"{type(e).__name__}: {e}")

    def cancel(self):
        """Stop starting new checks; let the ones in progress finish."""
        self._cancel_asked = True
        if self.ctx:
            self.ctx.cancel.set()

    def stop_now(self):
        """Also abandon checks in progress (their files stay unchecked)."""
        self._cancel_asked = self._stop_now_asked = True
        if self.ctx:
            self.ctx.cancel.set()
            self.ctx.stop_now.set()

    def stop_level(self) -> int:
        """0 not asked to stop, 1 asked to stop after the checks in progress, 2 asked to stop now."""
        return 2 if self._stop_now_asked else 1 if self._cancel_asked else 0


class Job(QThread):
    """Run fn(*args) in the background; emit its result or error text."""
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args, parent=None):
        super().__init__(parent)
        self.fn, self.args = fn, args

    def run(self):
        try:
            self.done.emit(self.fn(*self.args))
        except Exception as e:
            self.failed.emit(str(e) or type(e).__name__)


class LogBridge(QObject, logging.Handler):
    """Forwards engine log records to the GUI."""
    record = Signal(str, str)   # level, message

    def __init__(self):
        QObject.__init__(self)
        logging.Handler.__init__(self)
        self.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))

    def emit(self, rec):  # logging.Handler API
        try:
            self.record.emit(rec.levelname, self.format(rec))
        except RuntimeError:
            pass


def run_job(owner, fn, *args, on_done=None, on_fail=None, key=None, busy=()):
    """Run fn in the background; keeps a reference on `owner` so the thread isn't garbage-collected.

    key: only one job with this key at a time per owner; asking again while it runs does nothing and returns
    None, so a double click can never start the same work twice. busy: widgets disabled while it runs.
    Nothing starts on a window that has been shut down (shutdown_window): a thread still running at exit
    makes Qt abort."""
    win = owner.window() if hasattr(owner, "window") and callable(owner.window) else None
    if getattr(win, "_shut_down", False) or getattr(owner, "_shut_down", False):
        return None
    if key is not None:
        keys = getattr(owner, "_job_keys", None)
        if keys is None:
            keys = owner._job_keys = set()
        if key in keys:
            return None
        keys.add(key)
    if busy and not isinstance(busy, (list, tuple)):
        busy = (busy,)
    for w in busy:
        w.setEnabled(False)

    def release():
        if key is not None:
            owner._job_keys.discard(key)
        for w in busy:
            try:
                w.setEnabled(True)
            except RuntimeError:        # the widget is gone (dialog closed)
                pass
    j = Job(fn, *args, parent=owner)
    j.finished.connect(release)
    jobs = getattr(owner, "_jobs", None)
    if jobs is None:
        jobs = owner._jobs = []
    jobs.append(j)
    if on_done:
        j.done.connect(on_done)
    if on_fail:
        j.failed.connect(on_fail)
    j.finished.connect(lambda: jobs.remove(j) if j in jobs else None)
    j.start()
    return j


def _tb() -> str:  # pragma: no cover
    return traceback.format_exc()

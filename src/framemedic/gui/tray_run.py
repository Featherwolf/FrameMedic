"""A background run (the nightly scheduled task) with an icon in the notification area, so it's visible
and can be stopped. Used only on a normal desktop; a run while nobody is logged in stays invisible.

While the FrameMedic window is open, this icon hides: the window shows the run and can stop it."""
from __future__ import annotations

import os
import subprocess
import sys
import threading

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .. import APP_NAME, engine, proc

PHASES = {"inventory": "Listing files", "plex": "Asking Plex", "drives": "Drive health", "replace": "Replacements",
          "paused": "Paused", "done": "Finished", "stopping": "Stopping"}     # check phases arrive already named


def open_window() -> None:
    """Start the FrameMedic window (it brings an already open one to the front instead)."""
    try:
        from .. import proc
        if getattr(sys, "frozen", False):
            proc.set_priorities(subprocess.Popen([sys.executable], close_fds=True))
        else:
            exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            src = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            proc.set_priorities(subprocess.Popen([exe if os.path.exists(exe) else sys.executable, "-m",
                                                  "framemedic"], cwd=src, close_fds=True))
    except OSError as e:
        engine.log.info("couldn't open the FrameMedic window: %s", e)


def describe(phase: str, done: int, total: int, current: str = "") -> str:
    name = PHASES.get(phase, phase or "Working")
    if total:
        return f"{name}: {done:,} of {total:,}"
    return current or name


class _Bridge(QObject):
    progress = Signal(str, int, int, str)
    finished = Signal()


_app = None      # kept for the life of the process: Qt objects must go before the application object


def run_with_tray(ctx, run_fn):
    """Run run_fn() (an engine.run) on a worker thread while showing a tray icon. Returns its result."""
    global _app
    app = _app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        return run_fn()
    from . import icon
    bridge = _Bridge()
    who = "Scheduled scan" if getattr(ctx, "started_by", "") == "task" else "Manual scan"   # (run with options)
    tray = QSystemTrayIcon(icon.app_icon())
    tray.setToolTip(f"{APP_NAME}: {who.lower()} starting")
    menu = QMenu()
    status = menu.addAction(f"{who}: starting")      # what it's doing now
    status.setEnabled(False)
    menu.addAction("Open FrameMedic", open_window)
    menu.addSeparator()
    stop = menu.addAction("Stop this scan (progress is saved)")

    def show_stopping():
        """The menu says what a press does now: stopping already (asked here or from the window) → Stop now."""
        if ctx.stop_now.is_set():
            stop.setEnabled(False)
            stop.setText("Stopping now...")
            tray.setToolTip(f"{APP_NAME}: stopping now")
        elif ctx.cancel.is_set():
            stop.setText("Stop now (abandon the checks in progress)")
            tray.setToolTip(f"{APP_NAME}: stopping after the checks in progress")

    def do_stop():
        """First after the checks in progress; a second time, abandoning those too (checked next time)."""
        if not ctx.cancel.is_set():
            ctx.cancel.set()
        else:
            ctx.cancel.set()
            ctx.stop_now.set()
        show_stopping()
    stop.triggered.connect(do_stop)
    menu.aboutToShow.connect(show_stopping)     # (a stop asked from the window: the menu says so when opened)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda reason: open_window() if reason in (QSystemTrayIcon.Trigger,
                                                                      QSystemTrayIcon.DoubleClick) else None)

    def follow_window():
        """Hide while the FrameMedic window is open (it shows this run), show again when it closes."""
        tray.setVisible(not proc.gui_running())
    follow_window()
    watch = QTimer(interval=5000, timeout=follow_window)
    watch.start()

    def show_progress(ph, d, t, cur):
        text = describe(ph, d, t, cur)
        status.setText(f"{who}: {text}"[:80])
        if ctx.cancel.is_set():
            show_stopping()
        else:
            tray.setToolTip(f"{APP_NAME}: {who.lower()}\n{text}"[:127])
    bridge.progress.connect(show_progress)
    ctx.progress = lambda ph, d, t, cur="": bridge.progress.emit(ph, d, t, cur)
    out: dict = {}

    def work():
        try:
            out["result"] = run_fn()
        except BaseException as e:      # re-raised on the main thread below
            out["error"] = e
        bridge.finished.emit()

    def finished():
        watch.stop()
        st = out.get("result") or {}
        bad = len(st.get("new_corrupt") or [])
        replaced = sum(1 for o in st.get("outcomes") or [] if o.get("outcome") == "replaced")
        if tray.isVisible() and (bad or replaced):
            tray.showMessage(APP_NAME, f"{who} finished: {bad} new corrupt file(s), {replaced} replaced. "
                                       "Open FrameMedic for details.", QSystemTrayIcon.Information, 8000)
            QTimer.singleShot(9000, app.quit)
        else:
            app.quit()
    bridge.finished.connect(finished)
    t = threading.Thread(target=work, name="framemedic-run", daemon=True)
    t.start()
    app.exec()
    watch.stop()
    tray.hide()
    t.join(timeout=5)
    # tear the tray down explicitly, in order, while the application still exists (otherwise Python frees
    # them in any order at exit and Qt crashes on the way out)
    import shiboken6
    for obj in (tray, menu, watch, bridge):
        try:
            shiboken6.delete(obj)
        except RuntimeError:
            pass
    if "error" in out:
        raise out["error"]
    return out.get("result")

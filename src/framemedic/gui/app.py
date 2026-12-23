"""Main window."""
from __future__ import annotations

import os
import threading
import sys

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMenu,
                               QProgressBar, QPushButton, QStackedWidget, QStatusBar, QVBoxLayout, QWidget,
                               QDialog, QDialogButtonBox, QPlainTextEdit)

from .. import APP_ID, APP_NAME, __version__, credstore, engine, paths, reports, settings as settings_mod, store
from .. import health as health_mod
from . import icon, theme
from .page_connections import ConnectionsPage
from .page_dashboard import DashboardPage
from .page_drives import DrivesPage
from .page_files import FilesPage
from .page_logs import LogsPage
from .page_replacements import ReplacementsPage
from .page_settings import SettingsPage
from .widgets import confirm, error, error_with_action, info
from .worker import LogBridge, ScanWorker
from .shell import open_path

SUPPORT_URL = "https://ko-fi.com/feather_wolf"

PAGES = [("dashboard", "Dashboard"), ("files", "Files"), ("replacements", "Replacements"), ("drives", "Drives"),
         ("connections", "Connections"), ("settings", "Settings"), ("logs", "Activity log")]


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(icon.app_icon())
        self.resize(1280, 860)
        self.con = store.connect()
        self._ctx = None
        self.worker: ScanWorker | None = None

        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        side = QWidget()
        side.setObjectName("nav")
        side.setFixedWidth(210)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 12)
        bb = QWidget()
        bb.setObjectName("brandBox")
        bl = QHBoxLayout(bb)
        bl.setContentsMargins(16, 14, 16, 6)
        bl.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(icon.app_icon().pixmap(28, 28))
        brand = QLabel(APP_NAME)
        brand.setObjectName("brand")
        bl.addWidget(logo)
        bl.addWidget(brand, 1)
        sl.addWidget(bb)
        from .sidebar import NavList
        self.nav = NavList()
        self.nav.setObjectName("nav")
        from . import theme as _theme
        from .widgets import NavDelegate
        self.nav.setItemDelegate(NavDelegate(lambda: _theme.current["status"]["corrupt"], self.nav))
        for _, label in PAGES:
            self.nav.addItem(label)
        self.nav.addItem("About")
        self.nav.currentRowChanged.connect(self.show_page)
        sl.addWidget(self.nav)
        sl.addStretch(1)
        from .sidebar import FitScroll, StatusBlock
        self.side_status = StatusBlock()          # at a glance: the run, the connections, the drives
        box = QVBoxLayout()
        box.setContentsMargins(10, 0, 10, 6)
        box.addWidget(FitScroll(self.side_status))      # scrolls when open groups don't fit (the pages never do)
        sl.addLayout(box)
        self.findings: list[dict] = []
        self.lib_status: dict[str, bool] = {}     # library folder -> reachable (checked in the background)
        self.quarantine_held = False               # a library folder holds the quarantine folder (background)
        self.queue_progress: dict[int, str] = {}   # replacement -> how its download is getting on (background)
        self._run_text = ""
        self._glance_at = 0.0
        sup = QPushButton("\u2665  Support FrameMedic")
        sup.setObjectName("supportLink")
        sup.setCursor(Qt.PointingHandCursor)
        sup.setToolTip(SUPPORT_URL)
        sup.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(SUPPORT_URL)))
        sr = QHBoxLayout()
        sr.setContentsMargins(12, 0, 12, 6)
        sr.addWidget(sup)
        sr.addStretch(1)
        sl.addLayout(sr)
        self.run_btn = QPushButton("Run now")
        self.run_btn.setObjectName("primary")
        m = QMenu(self.run_btn)
        m.addSection("What to run now")
        for label, only, tip in (
                ("Full scan", "full", "Quick checks, deep checks and checksums, then replacements"),
                ("New files only", "newfiles", "Check only new and changed files, and new copies that replacements are "
                                               "waiting on, then replace what's broken (in Auto-replace mode). The "
                                               "backlog waits for a full scan."),
                ("Quick checks only", "quick", "Does each file open, with video and a real length? Fast."),
                ("Deep checks only", "deep", "Decode samples of files already quick-checked"),
                ("Checksums only", "checksums", "Take and re-verify checksums (silent corruption)")):
            a = m.addAction(label, lambda o=only: self.start_scan(respect_hours=False, only=o))
            a.setToolTip(tip)
        m.addSeparator()
        m.addAction("Sample: 200 random files (report only)",
                    lambda: self.start_scan(True, sample=200, respect_hours=False))
        m.addAction("Full scan, report only (no replacements)",
                    lambda: self.start_scan(report_only=True, respect_hours=False))
        m.addAction("Full scan, stopping at the end of active hours", lambda: self.start_scan(respect_hours=True))
        m.setToolTipsVisible(True)
        self.run_btn.clicked.connect(self.run_clicked)
        self.run_menu = QPushButton("")
        self.run_menu.setToolTip("Choose what to run: quick, deep, checksums, a sample...")
        self.run_menu.setMenu(m)
        self.run_menu.setFixedWidth(34)
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setObjectName("danger")
        self.stop_btn.clicked.connect(lambda: self.stop_any(shown=self._shown_stop))   # any run (see stop_any)
        self.stop_btn.hide()
        self._stop_state = 0            # how far a stop has gone at the last look (see stop_level)
        self._shown_stop = (0, False)   # what Stop shows: (that level, this window's scan?)
        self._run_seen = False          # a run (here or elsewhere) at the last look
        rb = QHBoxLayout()
        rb.setContentsMargins(12, 0, 12, 0)
        rb.setSpacing(4)
        rb.addWidget(self.run_btn, 1)
        rb.addWidget(self.run_menu)
        sl.addLayout(rb)
        sb2 = QHBoxLayout()
        sb2.setContentsMargins(12, 4, 12, 0)
        sb2.addWidget(self.stop_btn)
        sl.addLayout(sb2)
        h.addWidget(side)

        self.stack = QStackedWidget()
        h.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        self.pages = {
            "dashboard": DashboardPage(),
            "files": FilesPage(lambda: self.con, self.ctx),
            "replacements": ReplacementsPage(lambda: self.con, self.ctx),
            "drives": DrivesPage(lambda: self.con),
            "connections": ConnectionsPage(),
            "settings": SettingsPage(),
            "logs": LogsPage(),
        }
        for key, _ in PAGES:
            self.stack.addWidget(self.pages[key])
        self.stack.addWidget(self._about())
        d = self.pages["dashboard"]
        d.export_requested.connect(self.export)
        d.navigate.connect(self.go_to)
        d.on_release_brake = self.release_brake
        d.review_junk = self.review_junk
        d.start_first_scan = lambda: self.start_scan(respect_hours=False, quick_only=True)
        d.open_update = lambda: self.open_updater(self._update_info)
        d.refresh_again = self.refresh_current
        d.fix_task = lambda: self.fix_task()
        d.dismiss_tip = self.dismiss_tip
        d.on_refresh_request = lambda: self.stack.currentIndex() == 0 and self.refresh_current()
        d.run_panel.stop_clicked.connect(lambda: self.stop_any(shown=self._shown_stop))
        for k in ("files", "replacements", "connections", "settings"):
            self.pages[k].changed.connect(self.settings_changed)
        self.pages["connections"].changed.connect(self.check_connections)
        self.pages["drives"].changed.connect(self.update_badges)
        self.pages["settings"].theme_changed.connect(self.apply_theme)
        self.pages["settings"].setup_requested.connect(self.run_setup)
        try:      # following Windows: switch when Windows does
            QApplication.instance().styleHints().colorSchemeChanged.connect(
                lambda *_: theme.chosen_mode() == "system" and self.apply_theme())
        except (AttributeError, RuntimeError):
            pass
        self.pages["connections"].retry = self.check_connections
        self.pages["replacements"].retry = self.check_connections
        self.pages["replacements"].open_connections = lambda: self.go_to("connections")
        from .. import health
        self._demo = os.environ.get("FRAMEMEDIC_DEMO") == "1"     # screenshots: invented connections
        self.health = {} if self._demo else health.load()
        self._health_busy = False
        self.pages["connections"].health = self.health
        self.pages["replacements"].show_health(self.health)

        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.phase = QLabel("Ready")
        self.bar = QProgressBar()
        self.bar.setFixedWidth(220)
        self.bar.setTextVisible(False)
        self.bar.hide()
        self.current = QLabel("")
        self.current.setObjectName("muted")
        self.status.addWidget(self.phase)
        self.status.addWidget(self.bar)
        self.status.addWidget(self.current, 1)

        self.bridge = LogBridge()
        self.bridge.record.connect(self.pages["logs"].append)
        engine.log.addHandler(self.bridge)
        self.refresh_timer = QTimer(self, interval=8000, timeout=self.refresh_live)
        self.nav.setCurrentRow(0)
        QTimer.singleShot(50, self.first_run_hint)
        self.update_btn = QPushButton("")
        self.update_btn.setObjectName("primary")
        self.update_btn.hide()
        self.update_btn.clicked.connect(lambda: self.open_updater(self._update_info))
        self.status.addPermanentWidget(self.update_btn)
        self._update_info = None
        QTimer.singleShot(4000, lambda: self.background_update_check(at_start=True))
        # then every few minutes: is a check due (every N hours), and can an automatic install go ahead?
        self.update_timer = QTimer(self, interval=15 * 60 * 1000, timeout=self.background_update_check)
        self.update_timer.start()
        self._auto_declined, self._auto_box, self._auto_path = "", None, None
        QTimer.singleShot(2500, self.startup_task_repair)
        self._quitting = False
        self._setup_tray()
        from .widgets import install_wheel_guard
        install_wheel_guard(QApplication.instance())
        QTimer.singleShot(1500, self.check_connections)
        self.health_timer = QTimer(self, interval=5 * 60 * 1000, timeout=self.check_connections)
        self.health_timer.start()
        self.badge_timer = QTimer(self, interval=30 * 1000, timeout=self.update_badges)
        self.badge_timer.start()
        QTimer.singleShot(800, self.update_badges)
        # the run going on now (here or the nightly one): the Dashboard's panel, Stop, the tray
        self.run_timer = QTimer(self, interval=2000, timeout=self.poll_run)
        self.run_timer.start()
        QTimer.singleShot(300, self.poll_run)

    # ---- helpers
    def go_to(self, key: str):
        """Open a page. 'settings:tools' opens Settings at the Tools; 'settings:<section>' at that section (where
        the cause of a notice is set). 'files:bitrot', 'files:corrupt' and 'files:search:<text>' open Files showing
        those files."""
        page, _, section = key.partition(":")
        if page == "about":                                   # the last item, after the pages
            self.nav.setCurrentRow(self.nav.count() - 1)
            return
        was = self.stack.currentWidget()
        if page == "files" and section:
            self.pages["files"].show_view(section, load=False)   # (loads once, when the page opens)
        self.nav.setCurrentRow([p[0] for p in PAGES].index(page))
        if page == "settings" and section == "tools":
            QTimer.singleShot(50, self.pages["settings"].focus_tools)
        elif page == "settings" and section:
            QTimer.singleShot(50, lambda: self.pages["settings"].focus_section(section))
        elif page == "files" and section and was is self.pages["files"]:
            self.pages["files"].reload()             # (it was open already: opening it didn't reload it)

    def ctx(self):
        if self._ctx is None:
            self._ctx = engine.Context(settings_mod.load())
        return self._ctx

    def settings_changed(self):
        self._ctx = None
        self._imports_every = 1                    # (a new "check new downloads every" applies at once)
        from .. import updater
        if self._update_info and self._update_info.get("prerelease"):
            self.set_update_available(updater.pending_update())       # betas may have been switched off
        self.refresh_current()
        self.update_badges()

    def show_page(self, i):
        self.stack.setCurrentIndex(i)
        self.refresh_current()

    def refresh_current(self):
        i = self.stack.currentIndex()
        if i >= len(PAGES):
            return
        key = PAGES[i][0]
        page = self.pages[key]
        try:
            if key == "dashboard":
                page.refresh(self.con, self.ctx(), settings_mod.load()["mode"],
                             running=bool(self.worker and self.worker.isRunning()) or self._run_seen)
            elif hasattr(page, "reload"):
                page.reload()
        except Exception as e:  # never let a refresh take the window down
            engine.log.exception("refresh failed")
            self.phase.setText(f"Refresh failed: {e}")

    def refresh_live(self):
        if self.stack.currentIndex() == 0:
            self.refresh_current()

    def first_run_hint(self):
        """After an install or update, the release notes come first. Then a fresh install opens the setup
        wizard; existing users are marked as set up and never see it."""
        from . import wizard
        s = settings_mod.load()
        if self._demo:
            return
        last = s["ui"].get("last_seen_version") or ""
        if last != __version__:
            from .dialog_versions import WhatsNewDialog
            WhatsNewDialog(self, last_seen=last or None).exec()
            s = settings_mod.load()
            s["ui"]["last_seen_version"] = __version__
            settings_mod.save(s)
        if wizard.needed(s):
            self.run_setup()
        elif not s["ui"].get("setup_done"):
            s["ui"]["setup_done"] = True
            settings_mod.save(s)

    def run_setup(self):
        from . import wizard
        before = settings_mod.load()
        w = wizard.SetupWizard(self)
        ok = w.exec()
        s = w.collect() if ok else settings_mod.load()
        if not ok and (s["connections"] != before["connections"] or s.get("folders") != before.get("folders")):
            if not confirm(self, "Setup cancelled", "Keep the libraries you added during setup?", "Keep them"):
                old_ids = {c["id"] for c in before["connections"]}
                for c in s["connections"]:
                    if c["id"] not in old_ids:
                        credstore.delete_secret(f"conn:{c['id']}")
                s["connections"], s["folders"] = before["connections"], before.get("folders", [])
        s["ui"]["setup_done"] = True          # cancelled too: it can be run again from Settings
        settings_mod.save(s)
        self.settings_changed()
        self.check_connections()
        if not ok:
            return
        if s["schedule"]["enabled"] and (not before["schedule"].get("enabled") or any(
                s["schedule"].get(k) != before["schedule"].get(k) for k in ("start_at", "end_at"))):
            self.fix_task()
        elif not s["schedule"]["enabled"] and before["schedule"].get("enabled"):
            from .. import scheduler
            scheduler.remove()
        self.go_to("dashboard")
        if w.start_scan_requested() and not (self.worker and self.worker.isRunning()):
            self.start_scan(report_only=True, respect_hours=False, quick_only=True)     # a first look, nothing more

    # ---- scanning
    def run_clicked(self):
        """Run now. With an end time set, offer to keep to FrameMedic active hours or ignore them."""
        import datetime as dt
        from PySide6.QtWidgets import QMessageBox
        from .. import active_hours
        sch = settings_mod.load()["schedule"]
        if not active_hours.normalise(sch["start_at"], sch.get("end_at"))[1]:
            return self.start_scan(respect_hours=False)
        nowdt = dt.datetime.now()
        inside = active_hours.in_window(nowdt, sch["start_at"], sch["end_at"])
        box = QMessageBox(self)
        box.setWindowTitle("Run now")
        box.setIcon(QMessageBox.Question)
        if inside:
            box.setText(f"FrameMedic active hours end at {sch['end_at']}.\n\nStop at {sch['end_at']} and continue in the "
                        "next window, or keep going until the run is finished?")
            keep = box.addButton(f"Stop at {sch['end_at']}", QMessageBox.AcceptRole)
        else:
            box.setText(f"It's outside FrameMedic active hours ({sch['start_at']}-{sch['end_at']}).\n\n"
                        "Run now anyway? It keeps going until finished or until you press Stop.")
            keep = None
        ignore = box.addButton("Ignore active hours" if inside else "Run anyway", QMessageBox.AcceptRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        box.exec()
        if keep is not None and box.clickedButton() is keep:
            self.start_scan(respect_hours=True)
        elif box.clickedButton() is ignore:
            self.start_scan(respect_hours=False)

    def start_scan(self, report_only=False, sample=None, respect_hours=False, quick_only=False, only=None,
                   paths=None):
        if self.worker and self.worker.isRunning():
            self.phase.setText("A scan is already running.")
            return
        if engine.run_active() and engine.lock_held_here():
            info(self, "Busy", "FrameMedic is restoring, deleting or installing something right now. Try again in "
                               "a moment.")
            return
        if engine.run_active():
            info(self, "Scan running", "Another scan is going right now (usually the scheduled scan), so a new one "
                                       "can't start on top of it. Stop it first (Stop in the sidebar, on the "
                                       "Dashboard or in the notification-area menu), or wait for it to finish.")
            return
        self.worker = ScanWorker(report_only=report_only, sample=sample, respect_hours=respect_hours,
                                 quick_only=quick_only, only=only, paths=paths)
        self._run_text = "Checking new downloads" if paths else {
            "quick": "Quick checks", "deep": "Deep checks", "checksums": "Checksums", "newfiles": "New files"}.get(
            only or ("quick" if quick_only else ""), "Scanning")
        self.worker.progress.connect(self.on_progress)
        self.worker.finished_ok.connect(self.on_done)
        self.worker.failed.connect(self.on_fail)
        self.run_btn.setEnabled(False)
        self.run_menu.setEnabled(False)
        self.bar.show()
        self.bar.setRange(0, 0)
        self.phase.setText("Starting...")
        self.refresh_timer.start()
        self.worker.start()
        self.poll_run()
        QTimer.singleShot(300, self.poll_run)

    def stop_level(self, mine: bool, other: bool, snap: dict | None) -> int:
        """How far a stop has gone, worked out from what's true now (never remembered, so a new run starts
        at 0): 0 not asked to stop, 1 stopping after the checks in progress (asked to, or out of time), 2
        abandoning those too."""
        if mine:
            lvl = self.worker.stop_level()
            if snap and snap.get("stop_now"):
                lvl = 2
            elif snap and snap.get("stopping"):
                lvl = max(lvl, 1)
            return lvl
        if not other:
            return 0
        if (snap and snap.get("stop_now")) or engine.stop_now_requested():
            return 2
        if (snap and snap.get("stopping")) or engine.stop_requested():
            return 1
        return 0

    def stop_scan(self):
        """Stop this window's scan: first after the checks in progress, a second time now."""
        self.stop_any()

    def stop_any(self, now_too_allowed: bool = True, quiet: bool = False, shown: tuple | None = None) -> bool:
        """Stop whatever run is going: this window's scan, or one in another process (the nightly task, a
        command line). The first press lets the checks in progress finish; the second abandons them. shown:
        (stop level, this window's scan?) as the button showed them: a click never goes further than its
        label said (Stop never becomes Stop now), and never reaches another run than the one it showed. True
        when a run is stopping (now or already); False when no run is going or the request couldn't be
        made."""
        mine, other, snap = self.run_state()
        if not (mine or other) or (shown is not None and bool(shown[1]) != mine):
            self.poll_run()
            return False
        lvl = self.stop_level(mine, other, snap)
        want = min(2, (shown[0] if shown is not None else lvl) + 1)     # what this click asks for
        if not now_too_allowed:
            want = 1
        if lvl >= want:
            self.poll_run()
            return True
        now_too = want == 2
        if mine:
            (self.worker.stop_now if now_too else self.worker.cancel)()
        elif not engine.request_stop(now_too=now_too):
            if not quiet:
                error(self, "Stop", "Couldn't ask the scan to stop (its stop request couldn't be saved in "
                                    "FrameMedic's data folder).")
            return False
        self.phase.setText("Stopping now: the checks in progress are abandoned." if now_too else
                           "Stopping after the checks in progress (progress is saved)...")
        self.poll_run()
        return True

    def stop_for_update(self) -> bool:
        """Ask the run to stop (after the checks in progress) so an update can install. Safe to ask again: a
        run already stopping is left as it is. False if no run is going or it couldn't be asked."""
        self._no_short_pause = True                # (stopped for an update: not your Stop, no pause)
        return self.stop_any(now_too_allowed=False, quiet=True)

    def run_state(self) -> tuple[bool, bool, dict | None]:
        """(this window's scan, a run in another process, that run's live details or None). The details count
        only if they come from the process that's running: this one for the window's own scan, another live
        one otherwise (a file left by a run that crashed is ignored). The run lock held by this window for
        a restore, Ready to delete or an install isn't a run."""
        from .. import live as live_mod, proc
        mine = bool(self.worker and self.worker.isRunning())
        try:
            other = False if mine else (engine.run_active() and not engine.lock_held_here())
        except Exception:
            other = False
        if not (mine or other):
            self._good_snap = None
            return mine, other, None
        snap = live_mod.read()
        if snap is None and getattr(self, "_good_snap", None) is not None and not getattr(self, "_snap_missed", False):
            snap, self._snap_missed = self._good_snap, True     # one failed read (mid-write): last look's details
        else:
            self._snap_missed = False
        if snap is not None:
            pid = snap.get("pid")
            ours = isinstance(pid, int) and pid == os.getpid()
            if snap.get("state") != "running" or (ours if other else not ours):
                snap = None
            elif other:
                # another process: still running, and started before this run did (not a later process that
                # was given the same ID after the run's own process ended, e.g. after a restart)
                began = proc.process_started(pid)
                started = snap.get("started") if isinstance(snap.get("started"), (int, float)) else 0
                if not proc.pid_alive(pid) or (began is not None and began > started + 5):
                    snap = None
        self._good_snap = snap
        return mine, other, snap

    def poll_run(self):
        """Every couple of seconds: the Dashboard's run panel, Stop in the sidebar, the tray menu."""
        try:
            mine, other, snap = self.run_state()
            # a run in another process with no details yet: shown once it's still there a poll later (a
            # scheduled start outside active hours takes the lock for a moment and ends)
            self._bare_polls = (getattr(self, "_bare_polls", 0) + 1) if (other and snap is None) else 0
            show = mine or (other and (snap is not None or self._bare_polls >= 2))
            self._stop_state = self.stop_level(mine, other, snap) if show else 0
            self._run_snap = snap
            self._run_mine = mine
            changed, self._run_seen = show != self._run_seen, show
            self.pages["dashboard"].run_panel.show_run(snap, show, self._stop_state, mine=mine)
            self._sync_stop_controls(show, mine)
            if changed:
                self.update_glance()
                if not show and self.stack.currentIndex() == 0:
                    self.refresh_current()           # a run just ended: its results
            elif show and not mine:
                self.update_glance(force=False)
        except Exception as e:                        # never let this take the window down
            engine.log.info("run status: %s", e)

    def _who(self, mine: bool) -> str:
        from .run_panel import who_of
        if mine and isinstance(getattr(self.worker, "paths", None), list):
            return "the check of new downloads"
        return "the manual scan" if mine else who_of(getattr(self, "_run_snap", None))

    def _sync_stop_controls(self, running: bool, mine: bool | None = None):
        mine = bool(self.worker and self.worker.isRunning()) if mine is None else mine
        st = min(self._stop_state, 2) if running else 0
        self._shown_stop = (st, mine)
        self.stop_btn.setVisible(running)
        self.stop_btn.setText(("Stop", "Stop now", "Stopping...")[st])
        self.stop_btn.setEnabled(st < 2)
        self.stop_btn.setToolTip((f"Stop {self._who(mine)} after the checks in progress finish (progress is saved)",
                                  "Abandon the checks in progress too; those files are checked next time",
                                  "Stopping")[st])
        self.run_btn.setEnabled(not running)
        self.run_menu.setEnabled(not running)
        self.run_btn.setToolTip("A scan is going; stop it first" if running and not mine else "")
        self._update_tray()

    def on_progress(self, phase, done, total, current):
        from .tray_run import describe
        self._update_tray("scanning, " + describe(phase, done, total, current))
        self._run_text = describe(phase, done, total, current)
        self.update_glance(force=False)
        names = {"inventory": "Listing files", "plex": "Asking media servers", "drives": "Drive health",
                 "replace": "Replacements", "paused": "Paused", "done": "Finished", "stopping": "Stopping"}
        self.phase.setText(names.get(phase, phase) + (f"  {done:,}/{total:,}" if total else ""))
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(done)
        else:
            self.bar.setRange(0, 0)
        self.current.setText(current)

    def _end_scan(self):
        QTimer.singleShot(0, self.poll_run)
        self.refresh_timer.stop()
        self.run_btn.setEnabled(True)
        self.run_menu.setEnabled(True)
        self.stop_btn.hide()
        self.bar.hide()
        self.current.setText("")
        self._ctx = None
        i = self.stack.currentIndex()
        if not (i < len(PAGES) and PAGES[i][0] == "settings"):     # (never undo edits you haven't saved yet)
            self.refresh_current()

    def _short_run_ended(self, stopped: bool) -> bool:
        """A short run of new downloads ended: it was automatic, so no dialog. Stopped by you (not by a scan that
        took over): none for three hours."""
        import time as _t
        paths = getattr(self.worker, "paths", None)
        if not (isinstance(paths, list) and paths):
            return False
        self._short_paused = bool(stopped and getattr(self.worker, "_cancel_asked", False) is True
                                  and not getattr(self, "_no_short_pause", False))
        self._no_short_pause = False
        if self._short_paused:
            self._imports_paused_until = _t.monotonic() + 3 * 3600
        return True

    def on_done(self, st):
        if self._short_run_ended(st.get("status") == "stopped"):
            self._end_scan()
            bad = len(st.get("new_corrupt") or [])
            if st.get("status") == "completed":
                self.phase.setText(f"Checked {st.get('probed', 0)} new download(s)" + (f": {bad} corrupt" if bad else ""))
            else:
                self.phase.setText("Stopped checking new downloads" +
                                   (" (paused for 3 hours)" if self._short_paused else ""))
            return
        self._end_scan()
        self.check_connections()
        from ..util import fmt_ts
        if st.get("status") == "outside_hours":
            self.phase.setText(f"Outside FrameMedic active hours; next window starts {fmt_ts(st['resume_at'])}")
            return
        rep = [o for o in st.get("outcomes", []) if o.get("outcome") == "replaced"]
        word = {"paused": "Paused (end of active hours)", "stopped": "Stopped", "completed": "Done"}.get(
            st.get("status"), "Done")
        self.phase.setText(f"{word} after {st['minutes']} min: "
                           f"{st['probed']:,} quick, {st['deep_checked']:,} deep checks, "
                           f"{len(st['new_corrupt'])} new corrupt, {len(st['new_suspect'])} new suspect, "
                           f"{len(rep)} replaced")

    def on_fail(self, msg):
        if self._short_run_ended(False):          # (nobody asked for it: noted, never a dialog)
            self._end_scan()
            engine.log.info("checking new downloads didn't go ahead: %s", msg)
            self.phase.setText("Checking new downloads didn't go ahead (see the activity log)")
            return
        page = getattr(self.worker, "fail_page", None)
        self._end_scan()
        self.phase.setText("The scan couldn't go ahead" if page else "The scan failed")
        label = {"settings:tools": "Open Tools", "connections": "Open Connections"}.get(page)
        if label:
            if error_with_action(self, "Scan", msg, label):
                self.show_window()           # (it may be in the notification area: the tray's Run now)
                self.go_to(page)
        else:
            error(self, "Scan", msg)

    def release_brake(self):
        # the brake the notice showed: if a newer one has come on since, releasing is refused (it stays on)
        shown = self.pages["dashboard"].brake_shown or engine.brake_text()
        if confirm(self, "Release the safety brake", "Release the brake and let replacements and automatic "
                                                      "deletions resume on the next scan? Only do this once you've "
                                                      "checked the drives and the flagged files.", "Release"):
            if not engine.release_brake(reviewed=shown) and engine.brake_message():
                info(self, "Safety brake", "The brake changed while you were deciding (a newer one was set), so it "
                                           "stays on. Look at the new reason and release it again if you're sure.")
            self.refresh_current()

    def review_junk(self):
        from .dialog_junk import JunkDialog
        JunkDialog(self.con, self.ctx(), self).exec()
        self.refresh_current()

    # ---- export
    def export(self, kind):
        ext = {"html": "HTML (*.html)", "pdf": "PDF (*.pdf)"}.get(kind, "CSV (*.csv)")
        default = os.path.join(os.path.expanduser("~"), "Documents",
                               f"{APP_ID}-{kind}.{'csv' if kind.startswith('csv') else kind}")
        path, _ = QFileDialog.getSaveFileName(self, "Export", default, ext)
        if not path:
            return
        try:
            if kind == "html":
                reports.export_html(self.con, path, self.ctx())
            elif kind == "pdf":
                from .pdf import export_pdf
                export_pdf(self.con, path, self.ctx())
            else:
                reports.export_csv(self.con, path, kind.split("-", 1)[1])
        except Exception as e:
            error(self, "Export", str(e))
            return
        self.phase.setText(f"Exported {path}")
        open_path(path)

    def _about(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(24, 20, 24, 16)
        from .widgets import page_header
        lay.addWidget(page_header(f"About {APP_NAME}", f"Version {__version__}. MIT licensed."))
        row = QHBoxLayout()
        b = QPushButton("Check for updates")
        b.setObjectName("primary")
        b.clicked.connect(lambda: self.open_updater(None))
        row.addWidget(b)
        wn = QPushButton("What's new")
        wn.clicked.connect(self.show_whats_new)
        row.addWidget(wn)
        ov = QPushButton("Install another version...")
        ov.setToolTip("Go back to an earlier version, or pick a specific one")
        ov.clicked.connect(self.open_versions)
        row.addWidget(ov)
        k = QPushButton("\u2665  Support FrameMedic on Ko-fi")
        k.setToolTip(SUPPORT_URL)
        k.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(SUPPORT_URL)))
        row.addWidget(k)
        row.addStretch(1)
        lay.addLayout(row)
        self.install_state = QLabel("")
        self.install_state.setObjectName("muted")
        self.install_state.setWordWrap(True)
        lay.addWidget(self.install_state)
        self.install_btn = QPushButton("Install FrameMedic")
        self.install_btn.setToolTip("Download the installer: Start menu shortcut, uninstall entry, updates in place")
        self.install_btn.clicked.connect(self.install_from_portable)
        irow = QHBoxLayout()
        irow.addWidget(self.install_btn)
        irow.addStretch(1)
        lay.addLayout(irow)
        self._show_install_state()
        thanks = QLabel("FrameMedic is free and open source. If it saves you from broken files, please consider "
                        f"<a href='{SUPPORT_URL}'>buying me a coffee on Ko-fi</a>. It keeps the project going.")
        thanks.setObjectName("muted")
        thanks.setWordWrap(True)
        thanks.setTextFormat(Qt.RichText)
        thanks.setOpenExternalLinks(True)
        lay.addWidget(thanks)
        from PySide6.QtWidgets import QTextBrowser
        t = QTextBrowser()
        t.setOpenExternalLinks(True)
        t.setMarkdown(_notices())
        lay.addWidget(t, 1)
        return w

    def _show_install_state(self):
        from .. import updater
        exe = updater.current_exe()
        inst = updater.install_dir()
        if not exe:
            self.install_state.setText("Running from source.")
            self.install_btn.hide()
        elif inst:
            self.install_state.setText(f"Installed in {inst}. Uninstall it from Windows Settings > Apps.")
            self.install_btn.hide()
        else:
            self.install_state.setText(f"Portable copy, running from {os.path.dirname(exe)}. Installing adds a Start "
                                       "menu shortcut and an uninstall entry; your settings and results are kept.")
            self.install_btn.show()

    def install_from_portable(self):
        """Download the latest installer (checksum-verified) and start it normally."""
        from .. import updater
        from .worker import run_job
        self.install_btn.setEnabled(False)
        self.install_btn.setText("Downloading the installer...")

        def work():
            info = updater.latest()
            if not info.get("setup_url"):
                raise updater.UpdateError("the latest release has no installer yet")
            path = updater.download(info, kind="setup")
            updater.run_setup(path, silent=False, new_version=info.get("version"), allow_same=True)
            return info["version"]

        def done(v):
            self.install_btn.setText("Install FrameMedic")
            self.install_btn.setEnabled(True)
            info(self, "Install FrameMedic", f"The FrameMedic {v} installer has started. When it's finished, start "
                                             "FrameMedic from the Start menu; you can delete this portable copy.")

        def fail(e):
            self.install_btn.setText("Install FrameMedic")
            self.install_btn.setEnabled(True)
            error(self, "Install FrameMedic", f"Couldn't get the installer: {e}")

        run_job(self, work, key="install", on_done=done, on_fail=fail)

    # ---- connection health and sidebar badges
    def check_connections(self):
        """Check Sonarr/Radarr/Plex/Jellyfin/Emby in the background and show the result everywhere."""
        from .. import health
        from .worker import run_job
        if self._health_busy or self._demo:
            return
        self._health_busy = True

        def done(res):
            self._health_busy = False
            self.health = res
            self.pages["connections"].show_health(res)
            self.pages["replacements"].show_health(res)
            self.update_badges()
            if self.stack.currentIndex() == 0:
                self.refresh_current()

        def fail(e):
            self._health_busy = False
            engine.log.info("connection check: %s", e)
        run_job(self, lambda: health.check_all(settings_mod.load()), on_done=done, on_fail=fail)

    def page_errors(self) -> dict:
        """{page: [reasons]} for the red "!" in the sidebar. Only cheap, already-known facts: nothing here
        touches the network or runs a tool."""
        from .. import advisor, drives, health, scheduler, smart
        s = settings_mod.load()
        out: dict[str, list[str]] = {}

        def flag(page, why):
            out.setdefault(page, []).append(why)
        if not settings_mod.library_roots(s):
            flag("connections", "No library folders yet")
        if self.quarantine_held:            # (worked out in the background: it reads the folders)
            flag("settings", "The quarantine folder is inside a library folder")
        for r in health.failing(s, self.health):
            flag("connections", f"Can't reach {r['name']}")
            if r["kind"] not in ("plex", "jellyfin", "emby"):        # media servers don't replace anything
                flag("replacements", f"Can't reach {r['name']}")
        if engine.brake_message():
            flag("replacements", "The safety brake is on")
        try:
            con = self.con
            n = con.execute("SELECT COUNT(*) FROM actions WHERE status='needs_attention'").fetchone()[0]
            if n:
                flag("replacements", f"{n} replacement(s) need attention")
            import time as _time
            from ..reports import CONFIRM_STUCK_SQL
            n = con.execute(CONFIRM_STUCK_SQL, (_time.time() - 86400,)).fetchone()[0]
            if n:
                flag("replacements", f"Sonarr/Radarr couldn't confirm {n} replacement(s) for over a day")
            from ..reports import BITROT_SQL
            bit = con.execute(BITROT_SQL).fetchone()[0]
            if bit:
                flag("files", f"{bit} file(s) changed silently (bitrot)")
            for d in smart.latest(con):
                if d["status"] == "failing":
                    flag("drives", f"{drives.title(d)} {drives.how_bad(d)}")
        except Exception:
            pass
        try:
            if any(p["level"] == "err" for p in engine.tool_problems(self.ctx().tools)):
                flag("settings", "FFmpeg wasn't found")
        except Exception:
            pass
        if s["schedule"].get("enabled") and advisor.task_cache_fresh():
            st = advisor._task_cache["value"] or {}
            other = scheduler.runs_other_copy(st) if st.get("installed") else None
            if not st.get("installed") and not st.get("error"):
                flag("settings", "The scheduled task is missing")
            elif other and not os.path.exists(other):
                flag("settings", "The scheduled task starts a copy of FrameMedic that no longer exists")
        if out:
            flag("dashboard", "See the notices on the dashboard")
        return out

    def apply_theme(self):
        """Re-style the whole window for the chosen light/dark mode and redraw what paints its own colours."""
        theme.apply(QApplication.instance())
        for key, page in self.pages.items():
            if key == "dashboard":
                continue
            if hasattr(page, "reload"):
                try:
                    page.reload()
                except Exception as e:
                    engine.log.info("restyle %s: %s", key, e)
        self.refresh_current()
        self.update_glance()
        for wdg in self.findChildren(QWidget):
            wdg.update()

    # ---- sidebar: at a glance, and Needs attention
    def update_glance(self, force: bool = True):
        """Sidebar status, one item per row, grouped: the run; each connection with its library folders;
        each drive."""
        import datetime as dt
        import time as _t
        from .. import active_hours, drives, smart
        if not force and _t.monotonic() - self._glance_at < 2:
            return
        self._glance_at = _t.monotonic()
        rows: list[tuple] = [("header", "Scan")]
        mine = bool(self.worker and self.worker.isRunning())
        if mine:
            rows.append(("item", self._run_text or "Scanning", "busy", "A scan is running", 0))
        elif getattr(self, "_run_seen", False):
            from .run_panel import short_text
            snap = getattr(self, "_run_snap", None)
            rows.append(("item", short_text(snap, compact=True, stopping=self._stop_state > 0) if snap
                         else "Scan in progress", "busy",
                         (short_text(snap) + ". " if snap else "") +
                         "A scan started outside this window (usually the scheduled scan); see the Dashboard", 0))
        else:
            sch = settings_mod.load()["schedule"]
            if sch.get("enabled"):
                nxt = active_hours.next_start(dt.datetime.now(), sch["start_at"])
                days = (nxt.date() - dt.date.today()).days
                day = "today" if days == 0 else "tomorrow" if days == 1 else nxt.strftime("%a")
                rows.append(("item", f"Next scan {day} {nxt:%H:%M}", "unknown", "Automatic scans are on", 0))
            else:
                rows.append(("item", "Automatic scans off", "unknown", "Turn them on in Settings > Schedule", 0))

        prog = getattr(self, "queue_progress", None) or {}
        if prog:                                   # replacements waiting for their new copy, and how it's going
            rows.append(("header", "Replacements"))
            try:
                ids = sorted(prog)[:3]
                labels = {a["id"]: a["label"] or os.path.basename(a["path"] or "") for a in self.con.execute(
                    f"SELECT id, label, path FROM actions WHERE id IN ({','.join('?' * len(ids))})", ids)}
            except Exception:
                labels = {}
            for aid in sorted(prog)[:3]:
                text = prog[aid]
                level = ("warn" if "see " in text else "busy" if text.startswith(("downloading", "importing"))
                         else "unknown")
                line = f"{labels.get(aid) or f'#{aid}'}: {text}"
                rows.append(("item", line, level, line, 0))
            if len(prog) > 3:
                rows.append(("item", f"and {len(prog) - 3} more (see Replacements)", "note", "", 0))

        s = settings_mod.load()
        demo = getattr(self, "_demo", False)
        conns = sorted((c for c in s["connections"] if c.get("enabled", True)),
                       key=lambda c: ({"sonarr": 0, "radarr": 1}.get(c["kind"], 2), c["name"].lower()))
        rows.append(("header", "Connections"))
        standalone = [f for f in s.get("folders", []) if f.get("enabled", True) and f.get("path")]
        if not conns and not standalone and not settings_mod.media_servers_on(s):
            rows.append(("item", "None yet", "note", "Add Sonarr, Radarr or a folder under Connections", 0))

        def health_level(h):
            return "unknown" if h is None else "ok" if h.get("ok") else "bad"

        groups = []
        for c in conns:
            if settings_mod.connected(c):
                h = {"ok": True} if demo else health_mod.result_for(self.health, c["id"], c.get("url", ""))
                level = health_level(h)
                tip = "not checked yet" if h is None else "connected" if h.get("ok") else h.get("problem", "can't connect")
            else:
                level, tip = "unknown", ("not connected: broken files are held in quarantine"
                                         if s["mode"] == "replace" and s["replace"].get("without_arr") == "quarantine"
                                         else "not connected: checked and reported only")
            groups.append((c["name"], level, f"{c['name']}: {tip}",
                           [l.get("local") or l["path"] for l in c.get("libraries", []) if l.get("enabled", True)]))
        if standalone:
            hold = s["mode"] == "replace" and s["replace"].get("without_arr") == "quarantine"
            groups.append(("Folders", "unknown", "Folders without Sonarr or Radarr: " +
                           ("broken files are held in quarantine" if hold else "checked and reported only"),
                           [f["path"] for f in standalone]))
        for name, level, tip, libs in groups:
            rows.append(("item", name, level, tip, 0))
            for lib in libs:
                path = os.path.normpath(lib)
                ok = True if demo else self.lib_status.get(path)
                rows.append(("item", path, "unknown" if ok is None else "ok" if ok else "bad",
                             f"{path}: " + ("not checked yet" if ok is None else
                                            "reachable" if ok else "not reachable from this PC"), 1))
        for kind, label in (("plex", "Plex"), ("jellyfin", "Jellyfin"), ("emby", "Emby")):
            if not s.get(kind, {}).get("enabled"):
                continue
            h = {"ok": True} if demo else health_mod.result_for(self.health, kind, s[kind].get("url", ""))
            rows.append(("item", label, health_level(h), f"{label}: " + ("not checked yet" if h is None else "connected"
                                                                        if h.get("ok") else h.get("problem", "can't connect")), 0))

        rows.append(("header", "Drives"))
        try:
            ds = smart.latest(self.con)
        except Exception:
            ds = []
        if not ds:
            rows.append(("item", "Not checked yet", "note", "Checked at the start of each scan"
                         if s["smart"].get("enabled", True) else "Use Drives > Check now", 0))
        for d in ds:
            said, colour = drives.look(d)
            if d["state"].get("virtual") and colour == "ok":
                continue                         # (a pool: its own drives are listed)
            level = {"corrupt": "bad", "suspect": "warn", "ok": "ok"}.get(colour, "unknown")
            rows.append(("item", drives.label(d), level, f"{drives.title(d)}: {said}. {drives.summary(d)}", 0))
        self.side_status.set_rows(rows)

    def refresh_findings(self):
        """The Setup check, worked out in the background (it reads the whole library summary)."""
        from .worker import run_job
        ctx = self.ctx()
        s = settings_mod.load()
        real_task = not self._demo          # (decided when the window opened: never this PC's task in demo mode)

        def work():
            from .. import advisor, reports, store
            con = store.connect()
            try:
                summary = reports.summary(con, ctx)
            finally:
                con.close()
            if real_task and not advisor.task_cache_fresh():
                advisor._task_status()
            libs = {os.path.normpath(p): os.path.isdir(p) for p in settings_mod.library_roots(s)}
            held = settings_mod.libraries_holding_quarantine(s)          # (reads the folders: worked out once)
            return advisor.findings(s, ctx, summary, check_task=real_task, held_libs=held), libs, bool(held)
        run_job(self, work, key="findings", on_done=self._set_findings,
                on_fail=lambda e: engine.log.info("setup check: %s", e))

    def refresh_queue(self):
        """How the replacements' downloads are getting on, read from Sonarr/Radarr's queues in the background,
        and only while some replacement is waiting for its new copy."""
        import time as _t
        from .worker import run_job
        if not self.isVisible() or _t.monotonic() - getattr(self, "_queue_at", -1e9) < 55:
            return                                  # (only while you can see it, once a minute)
        self._queue_at = _t.monotonic()
        try:
            on = settings_mod.load()["arr"].get("queue_progress", True)
            waiting = on and not self._demo and self.con.execute(
                "SELECT 1 FROM actions WHERE status='pending' AND imported IS NULL LIMIT 1").fetchone()
        except Exception:
            return
        if not waiting:
            self._set_queue({})
            return
        try:
            ctx = self.ctx()
        except Exception as e:
            engine.log.info("download queue: %s", e)
            return

        def work():
            from .. import store
            con = store.connect()
            try:
                return engine.replacement_progress(con, ctx)
            finally:
                con.close()
        run_job(self, work, key="queue", on_done=self._set_queue,
                on_fail=lambda e: engine.log.info("download queue: %s", e))

    def poll_new_imports(self):
        """Every few minutes while FrameMedic is open (arr.new_imports_minutes): ask Sonarr/Radarr what they
        imported since, and check those files now, in a short run, when no scan is going."""
        import time as _t
        from .worker import run_job
        if self._demo or _t.monotonic() < getattr(self, "_imports_paused_until", 0) \
                or _t.monotonic() - getattr(self, "_imports_at", -1e9) < 60 * getattr(self, "_imports_every", 1):
            return                                  # (cheap checks first: settings are read only when it's time)
        try:
            every = int(settings_mod.load()["arr"].get("new_imports_minutes", 15) or 0)
        except (TypeError, ValueError, KeyError):
            return
        self._imports_every = max(1, every)
        if every <= 0 or _t.monotonic() - getattr(self, "_imports_at", -1e9) < every * 60:
            return
        if (self.worker and self.worker.isRunning()) or engine.run_active():
            return                                  # (a scan checks new files first anyway)
        # any time while FrameMedic is open: a few files, a scan takes over
        self._imports_at = _t.monotonic()
        try:
            ctx = self.ctx()
        except Exception as e:
            engine.log.info("new downloads: %s", e)
            return
        run_job(self, lambda: engine.poll_new_imports(ctx), key="imports", on_done=self._check_new_imports,
                on_fail=lambda e: engine.log.info("new downloads: %s", e))

    def _check_new_imports(self, ready: list):
        if not ready or (self.worker and self.worker.isRunning()) or engine.run_active() \
                or getattr(self, "_shut_down", False) or getattr(self, "_quitting", False):
            return
        engine.log.info("checking %d new file(s) (imported by Sonarr/Radarr, or done in Tdarr)", len(ready))
        self.start_scan(paths=list(ready))

    def _set_queue(self, d: dict):
        if d == self.queue_progress:
            return
        self.queue_progress = dict(d)
        self.update_glance()
        self.pages["replacements"].set_progress(self.queue_progress)

    def _set_findings(self, result):
        """The Setup check's results show as dashboard notices (problems, warnings, tips); the library
        reachability it measured feeds the sidebar."""
        found, libs, *rest = result if isinstance(result, tuple) else (result, None)
        held = rest[0] if rest else None
        gen = settings_mod.folder_status_generation()     # who replaces what, just worked out: shown now
        if gen != getattr(self, "_folder_gen", None):
            self._folder_gen = gen
            if self.stack.currentIndex() < len(PAGES) and PAGES[self.stack.currentIndex()][0] in ("dashboard", "files"):
                self.refresh_current()
        if libs is not None and libs != self.lib_status:
            self.lib_status = libs
            self.update_glance()
        if held is not None and held != self.quarantine_held:
            self.quarantine_held = held
            self._apply_badges()
        if [(f["level"], f["text"]) for f in found] == [(f["level"], f["text"]) for f in self.findings]:
            return
        self.findings = found
        self.pages["dashboard"].findings = found
        if self.stack.currentIndex() == 0:
            self.refresh_current()

    def dismiss_tip(self, tip_id: str):
        s = settings_mod.load()
        d = s["ui"].setdefault("dismissed_tips", [])
        if tip_id not in d:
            d.append(tip_id)
        settings_mod.save(s)
        self.refresh_findings()

    def update_badges(self):
        if not (self.worker and self.worker.isRunning()):
            try:
                self._update_tray()
            except Exception:
                pass
        try:
            self.update_glance()
        except Exception as e:
            engine.log.info("sidebar status: %s", e)
        self.refresh_findings()
        self.refresh_queue()
        self.poll_new_imports()
        # a run in another process (the nightly task) changes things underneath the open page: keep it current (and
        # the drives in any case: this window's own scan checks them too)
        i = self.stack.currentIndex()
        page = PAGES[i][0] if i < len(PAGES) else ""
        if page == "drives" or page in ("dashboard", "replacements") and engine.run_active() and not (
                self.worker and self.worker.isRunning()):
            self.refresh_current()
        self._apply_badges()

    def _apply_badges(self):
        from .widgets import ERROR_ROLE, plain_tip
        try:
            errs = self.page_errors()
        except Exception as e:  # badges must never take the window down
            engine.log.info("sidebar badges: %s", e)
            return
        for i, (key, label) in enumerate(PAGES):
            it = self.nav.item(i)
            why = errs.get(key, [])
            if it.data(ERROR_ROLE) != why:
                it.setData(ERROR_ROLE, why)
                it.setToolTip(plain_tip("Needs attention: " + "; ".join(why)) if why else "")

    # ---- scheduled task
    def fix_task(self):
        from .. import advisor, scheduler
        from .worker import run_job
        sch = settings_mod.load()["schedule"]
        if not sch.get("enabled"):
            return

        def done(res):
            ok, msg = res
            advisor.refresh_task_status()
            if not ok:
                error(self, "Scheduled task", f"Couldn't set up the scheduled task:\n{msg}")
            else:
                engine.log.info("scheduled task now starts %s", scheduler.launch_command()[0])
            self.refresh_current()
            self.update_badges()
        run_job(self, lambda: scheduler.install_from_settings(sch), key="fix-task", on_done=done,
                on_fail=lambda e: error(self, "Scheduled task", str(e)))

    def startup_task_repair(self):
        from .. import advisor, scheduler
        from .worker import run_job

        def done(msg):
            if msg:
                engine.log.info(msg)
                advisor.refresh_task_status()
                self.refresh_current()
        run_job(self, lambda: scheduler.auto_repair(settings_mod.load()["schedule"]), key="task-repair", on_done=done,
                on_fail=lambda e: engine.log.info("scheduled task check: %s", e))

    # ---- updates
    def set_update_available(self, info):
        """Show (or clear, with None) the update notice in the status bar and on the dashboard."""
        self._update_info = info
        if info:
            self.update_btn.setText(f"Update to {info['version']}")
            self.update_btn.show()
        else:
            self.update_btn.hide()
        self.pages["dashboard"].update_info = info
        self.refresh_current()

    def background_update_check(self, at_start: bool = False):
        """At start-up and every few minutes: check GitHub when a check is due, then offer (or, with automatic
        install on, install) what it found."""
        from .. import updater
        up = settings_mod.load().get("updates", {})
        if not up.get("check_on_start", True):
            return
        if not updater.check_due(at_start, up.get("check_every_hours", 24)):
            self.set_update_available(updater.pending_update())    # found by an earlier check: keep showing it
            self._maybe_auto_install()
            return
        from .worker import run_job

        def done(_info):
            self.set_update_available(updater.pending_update())
            self._maybe_auto_install()
        run_job(self, updater.latest, key="update-check", on_done=done,
                on_fail=lambda e: engine.log.info("update check: %s", e))

    # ---- automatic install
    def _maybe_auto_install(self):
        from .. import updater
        if self._auto_box is not None or getattr(self, "_job_keys", set()) & {"auto-update"}:
            return                                   # already on its way
        info = updater.pending_update()
        mode = updater.install_mode()
        decision, why = updater.auto_install_decision(
            settings_mod.load(), info, scan_running=self._scan_running(), mode=mode,
            admin=bool(info) and updater.needs_admin(mode), declined=self._auto_declined)
        if decision == "notify" and info and getattr(self, "_auto_notified", "") != info["version"]:
            self._auto_notified = info["version"]
            engine.log.info("update %s: not installed automatically (%s)", info["version"], why)
            self.status.showMessage(f"FrameMedic {info['version']} is ready: {why}. Press Update to install.", 15000)
        if decision != "install":
            return
        target = updater.current_exe()
        if self._auto_path and self._auto_path[:3] == (info["version"], mode, target) \
                and self._auto_path[4:] == (self._asset(info, mode),) and os.path.exists(self._auto_path[3]):
            self._auto_ready(info, mode, self._auto_path[3])          # downloaded earlier, waited for a scan
            return
        self._auto_path = None                   # another version, kind of update or exe: download again
        from .worker import run_job

        def failed(e):
            updater.record_auto_failure(info["version"], str(e))
            engine.log.warning("automatic update to %s failed: %s", info["version"], e)
            self.status.showMessage(f"Couldn't update automatically: {e}. Press Update to try.", 15000)
        engine.log.info("downloading FrameMedic %s to install automatically", info["version"])
        run_job(self, lambda: updater.download(info, None, threading.Event(), kind=mode), key="auto-update",
                on_done=lambda p: self._auto_ready(info, mode, p), on_fail=failed)

    @staticmethod
    def _asset(info: dict, mode: str) -> str:
        """Which published file a download is (a re-run of the release workflow can replace it)."""
        return str((info or {}).get("setup_url" if mode == "setup" else "exe_url") or "")

    def _scan_running(self) -> bool:
        w = getattr(self, "worker", None)
        if w is not None and w.isRunning():       # (the last scan's worker stays here after it ends)
            return True
        try:
            return engine.run_active()
        except Exception:
            return True                              # can't tell: wait

    def _auto_ready(self, info: dict, mode: str, path: str):
        """Downloaded and verified: a minute's notice, then install (unless a scan started meanwhile)."""
        from PySide6.QtWidgets import QMessageBox
        from .. import updater as _u
        self._auto_path = (info["version"], mode, _u.current_exe(), path, self._asset(info, mode))
        box = QMessageBox(QMessageBox.Information, APP_NAME, "", parent=self)
        box.setModal(False)
        now_btn = box.addButton("Install now", QMessageBox.AcceptRole)
        later = box.addButton("Not now", QMessageBox.RejectRole)
        self._auto_box = box
        left = {"s": 60}

        def tick():
            box.setText(f"FrameMedic {info['version']} has been downloaded and verified. It installs and restarts "
                        f"FrameMedic in {left['s']} seconds. Your settings and results are kept.")
            left["s"] -= 1
            if left["s"] < 0:
                timer.stop()
                box.close()
                self._auto_box = None
                self._auto_install(info, mode, path)
        timer = QTimer(box, interval=1000, timeout=tick)

        def clicked(btn):
            timer.stop()
            self._auto_box = None
            if btn is later:
                self._auto_declined = info["version"]        # not again this session
                engine.log.info("automatic update to %s: you chose Not now", info["version"])
            else:
                self._auto_install(info, mode, path)
        box.buttonClicked.connect(clicked)
        tick()
        timer.start()
        box.show()
        if self.tray is not None and not self.isVisible():
            self.tray.showMessage(APP_NAME, f"Installing FrameMedic {info['version']} in a minute. Open FrameMedic "
                                  "to postpone it.", QSystemTrayIcon_Information(), 10000)

    def _auto_install(self, info: dict, mode: str, path: str):
        from .. import updater
        # everything is decided again now, from the settings and release as they are at this moment: you may
        # have turned automatic install or betas off, skipped this version, or a newer one may be out
        now_info = updater.pending_update()
        now_mode = updater.install_mode()
        if not self._auto_path or self._auto_path[1:4] != (mode, updater.current_exe(), path) \
                or self._auto_path[4:] != (self._asset(now_info or info, mode),):
            engine.log.info("automatic update to %s not installed: the download was for another kind of update",
                            info["version"])
            return
        decision, why = updater.auto_install_decision(
            settings_mod.load(), now_info, scan_running=self._scan_running(), mode=now_mode,
            admin=bool(now_info) and updater.needs_admin(now_mode), declined=self._auto_declined)
        if decision == "install" and QApplication.activeModalWidget() is not None:
            decision, why = "wait", "a dialog is open"           # never while you're in the middle of something
        if decision != "install" or not now_info or now_info.get("version") != info.get("version") \
                or now_mode != mode:
            engine.log.info("automatic update to %s not installed now (%s)", info["version"],
                            why if decision != "install" else "the release or install mode changed")
            return                                   # the next check decides again; the download is kept
        lock = engine.RunLock()
        try:
            lock.__enter__()                         # no scan can start while the files are swapped
        except Exception:
            engine.log.info("automatic update to %s waits: a scan is starting", info["version"])
            return
        engine.log.info("installing FrameMedic %s automatically", info["version"])
        try:
            updater.record_auto_attempt(info["version"])      # an unfinished install waits a day before retrying
        except OSError as e:
            engine.log.warning("automatic update to %s not installed: couldn't record the attempt (%s)",
                               info["version"], e)
            lock.__exit__(None, None, None)
            return
        try:
            if mode == "setup":
                lock.__exit__(None, None, None)      # the installer waits for FrameMedic itself
                lock = None
                updater.run_setup(path, silent=True, restart_app=True, new_version=info.get("version"))
                self.quit_app(force=True)
                return
            # a portable copy is never installed automatically (auto_install_decision only offers it)
            engine.log.info("automatic update to %s: a portable copy is updated by hand", info["version"])
        except Exception as e:
            updater.record_auto_failure(info["version"], str(e))
            engine.log.warning("automatic update to %s failed: %s", info["version"], e)
            self.status.showMessage(f"Couldn't update automatically: {e}. Press Update to try.", 15000)
        finally:
            if lock is not None:
                lock.__exit__(None, None, None)

    def show_whats_new(self):
        from .dialog_versions import WhatsNewDialog
        WhatsNewDialog(self, everything=True).exec()

    def open_versions(self):
        from .dialog_versions import VersionsDialog
        VersionsDialog(self, open_installer=lambda info: self.open_updater(info, chosen=True)).exec()

    def open_updater(self, info, chosen: bool = False):
        from .dialog_update import UpdateDialog
        from .. import updater
        d = UpdateDialog(self, info, scan_running=self._scan_running, chosen=chosen,
                         stop_scan=self.stop_for_update)      # the nightly run counts too
        d.restart_requested.connect(self.restart_into)
        d.quit_requested.connect(lambda: self.quit_app(force=True))
        d.exec()
        self.set_update_available(updater.pending_update())    # checked, skipped or still pending

    def restart_into(self, exe):
        from .. import updater
        engine.log.info("restarting into the updated version")
        updater.relaunch(exe)
        self._restarting = True
        self.quit_app(force=True)

    # ---- notification area (tray)
    def _setup_tray(self):
        from PySide6.QtWidgets import QSystemTrayIcon
        self.tray = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(icon.app_icon(), self)
        m = QMenu(self)
        self.tray_status = m.addAction("")            # what the run is doing (shown only during a run)
        self.tray_status.setEnabled(False)
        self.tray_status.setVisible(False)
        m.addAction("Open FrameMedic", self.show_window)
        m.addSeparator()
        self.tray_run = m.addAction("Run now", self._tray_run_or_stop)
        self.tray_quick = m.addAction("Quick check everything now",
                                      lambda: self.start_scan(respect_hours=False, quick_only=True))
        m.addSeparator()
        m.addAction("Quit FrameMedic", self.quit_app)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: self.show_window() if r in (QSystemTrayIcon.Trigger,
                                                                          QSystemTrayIcon.DoubleClick) else None)
        self._update_tray()
        self.tray.show()

    def _update_tray(self, text: str | None = None):
        """The tray menu and tooltip, from the last look at the run (poll_run). Its Run now / Stop item
        remembers what it offered, so a click does that, whatever changed since."""
        if not getattr(self, "tray", None):
            return
        from .run_panel import short_text, title_of
        mine = bool(self.worker and self.worker.isRunning())
        running = mine or getattr(self, "_run_seen", False)
        st = min(self._stop_state, 2) if running else 0
        if not running:
            self.tray_run.setText("Run now")
            self._tray_action = "run"
        else:
            self.tray_run.setText((f"Stop {self._who(mine)} (progress is saved)",
                                   "Stop now (abandon the checks in progress)", "Stopping...")[st])
            self._tray_action = ("stop", st, mine) if st < 2 else ""
        self.tray_run.setEnabled(bool(self._tray_action))
        self.tray_quick.setEnabled(not running)
        snap = getattr(self, "_run_snap", None)
        detail = short_text(snap, stopping=st > 0) if running and (snap or not mine) else ""
        label = (("Automatic check" if isinstance(getattr(self.worker, "paths", None), list) else "Manual scan")
                 if mine else title_of(snap) if snap else "")     # (no details: "Scan in progress")
        self.tray_status.setText(f"{label}: {detail}" if label and detail else detail)
        self.tray_status.setVisible(bool(detail))
        if text is None:
            text = ", ".join(x for x in (label.lower(), detail) if x) if running else "idle"
        self.tray.setToolTip(f"{APP_NAME}: {text}"[:127])

    def _tray_run_or_stop(self):
        act = getattr(self, "_tray_action", "run")
        if isinstance(act, tuple) and act[0] == "stop":
            self.stop_any(shown=act[1:])     # (does nothing if that run has ended meanwhile)
        elif act == "run":
            self.start_scan(respect_hours=False)      # (refuses if a run has started meanwhile)

    def show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_app(self, force: bool = False):
        """Really quit (the tray's Quit, or an update): the window's X only hides it, by default."""
        short = isinstance(getattr(self.worker, "paths", None), list)    # (an automatic check: not asked)
        if not force and not short and self.worker and self.worker.isRunning():
            self.show_window()
            if not confirm(self, "Scan running", "A scan is running. Stop it and quit? Progress is saved.",
                           "Stop and quit"):
                return
        if self.worker and self.worker.isRunning():
            self._no_short_pause = True
            if short:
                self.worker.stop_now()              # (its files are checked next time)
            self.worker.cancel()
            if not self.worker.wait(60000):         # checks in progress didn't finish: abandon them
                self.worker.stop_now()
                self.worker.wait(30000)
        self._quitting = True
        if getattr(self, "tray", None):
            self.tray.hide()
        engine.log.removeHandler(self.bridge)
        QApplication.instance().quit()

    def closeEvent(self, e):
        if self._quitting or getattr(self, "_restarting", False):
            e.accept()
            return
        ui = settings_mod.load().get("ui", {})
        if ui.get("close_to_tray", True) and getattr(self, "tray", None):
            e.ignore()
            self.hide()
            if not ui.get("tray_hint_shown"):
                scanning = bool(self.worker and self.worker.isRunning())
                self.tray.showMessage(APP_NAME, ("The scan carries on in the background. " if scanning else "") +
                                      "FrameMedic is still running in the notification area. Right-click its "
                                      "icon to open it or quit. (You can change this in Settings.)",
                                      QSystemTrayIcon_Information(), 8000)
                s = settings_mod.load()
                s["ui"]["tray_hint_shown"] = True
                settings_mod.save(s)
            return
        e.ignore()
        self.quit_app()


def _notices() -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))
    for name in ("THIRD_PARTY_NOTICES.md",):
        p = os.path.join(base, name)
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                return f.read()
    return "Third-party notices: see THIRD_PARTY_NOTICES.md in the source repository."


def QSystemTrayIcon_Information():  # noqa: N802 (Qt naming)
    from PySide6.QtWidgets import QSystemTrayIcon
    return QSystemTrayIcon.Information


def _database_ready() -> bool:
    """Open the database once before the window does. While it's being upgraded it needs a moment alone; if
    another FrameMedic (a run started by an older version, say) is busy saving, say so and offer to try again
    instead of failing."""
    import sqlite3
    from PySide6.QtWidgets import QMessageBox
    while True:
        try:
            store.connect().close()
            return True
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() and "busy" not in str(e).lower():
                raise
            box = QMessageBox(QMessageBox.Information, APP_NAME,
                              "FrameMedic's database is busy: a scan that's running is saving its progress. "
                              "Try again in a moment, or stop the scan from its icon near the clock.")
            again = box.addButton("Try again", QMessageBox.AcceptRole)
            box.addButton("Close", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is not again:
                return False


def main() -> int:
    from .. import proc as _proc
    _proc.set_priorities()          # normal priorities, even when opened from a scheduled scan in background mode
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_ID}.app")
        except Exception:
            pass
    engine.setup_logging()
    from .. import proc
    proc.hold_app_mutex()
    proc.hold_gui_mutex()
    try:
        from .. import updater
        updater.cleanup_after_update()
    except Exception:
        pass
    try:                                   # finish key clean-ups; drop saved folders that share a key
        from .. import credstore
        credstore.start_up(settings_mod)
    except Exception as e:
        engine.log.warning("start-up key clean-up: %s", e)
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    # one window per user and data folder: starting FrameMedic again brings the open one (perhaps hidden
    # in the tray) forward
    instance = proc.claim_window()
    if instance is None:
        return 0
    app.setQuitOnLastWindowClosed(False)        # the window may live on in the tray; quitting is explicit
    app.setWindowIcon(icon.app_icon())
    theme.apply(app)
    if not _database_ready():
        return 0
    w = MainWindow()
    # Python's garbage collector may run on any thread, e.g. a scan's worker thread; if it frees a Qt widget
    # there, Qt crashes. So cycles are collected here, on the window's thread, every few seconds instead.
    import gc
    gc.disable()
    w._gc_timer = QTimer(w, interval=5000, timeout=lambda: gc.collect())
    w._gc_timer.start()
    w._instance = instance
    w._show_watch = QTimer(w, interval=400, timeout=lambda: instance.show_requested() and w.show_window())
    w._show_watch.start()
    w.show()
    rc = app.exec()
    if not shutdown_window(w):
        # a helper is stuck (e.g. a read from a drive that stopped answering): leave without letting Qt
        # destroy a running thread; the database rolls back anything half-written on the next start
        import logging
        engine.log.warning("exiting with a background task still running")
        logging.shutdown()
        os._exit(rc)
    return rc


def shutdown_window(w) -> bool:
    """Let background helpers (tool and connection checks) finish before Qt goes away; a thread still
    running at exit makes Qt abort, which Windows reports as a crash. False when one is still running."""
    from PySide6.QtCore import QThread
    w._shut_down = True                        # no new background work from here on (run_job refuses)
    for tm in w.findChildren(QTimer):
        tm.stop()
    stuck = False
    for t in w.findChildren(QThread):
        if t.isRunning() and not t.wait(15000):
            stuck = True
    if getattr(w, "tray", None):
        w.tray.hide()
    return not stuck

"""Update wizard: check -> what's new -> download (verified) -> install and restart."""
from __future__ import annotations

import os
import threading
import webbrowser

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar, QPushButton,
                               QStackedWidget, QVBoxLayout, QWidget)

from .. import __version__, updater
from .worker import run_job
from .shell import open_path


def separate_data_folder() -> bool:
    """This copy keeps its data in its own folder (FRAMEMEDIC_HOME): its keys are kept apart from the copy you
    use every day, so going back to a version before 0.3.0 (which reads those) isn't offered from it."""
    return bool(os.environ.get("FRAMEMEDIC_HOME"))


class UpdateDialog(QDialog):
    restart_requested = Signal(str)        # path of the exe to start after quitting
    quit_requested = Signal()              # the installer takes over: just close the app
    _progress = Signal(int, int)

    STOP_WAIT_MINUTES = 15          # how long "Stop the scan and install" waits for the scan to end

    def __init__(self, parent=None, info: dict | None = None, scan_running=lambda: False, chosen: bool = False,
                 stop_scan=None):
        """chosen: install this exact version even if it isn't newer (going back to an earlier one).
        scan_running: is any scan going (this window's or the nightly one)? stop_scan: asks it to stop after the
        checks in progress (offered when a scan is in the way)."""
        super().__init__(parent)
        self.chosen = chosen
        self.stop_scan = stop_scan
        self._wait_timer = None
        self.setWindowTitle("Install another version" if chosen else "Update FrameMedic")
        self.resize(620, 440)
        self.info = info
        self.scan_running = scan_running
        self.cancel = threading.Event()
        self.new_exe = None
        self.kind = "exe"
        lay = QVBoxLayout(self)
        self.title = QLabel("")
        self.title.setObjectName("pageTitle")
        lay.addWidget(self.title)
        self.text = QLabel("")
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.RichText)
        self.text.setOpenExternalLinks(False)        # only this project's own pages are opened
        self.text.linkActivated.connect(updater.open_link)
        lay.addWidget(self.text)
        self.stack = QStackedWidget()
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(True)
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.addStretch(1)
        hl.addWidget(self.bar)
        hl.addStretch(1)
        self.stack.addWidget(QWidget())     # 0: empty
        self.stack.addWidget(self.notes)    # 1: release notes
        self.stack.addWidget(holder)        # 2: progress
        lay.addWidget(self.stack, 1)
        self.buttons = QHBoxLayout()
        self.buttons.addStretch(1)
        lay.addLayout(self.buttons)
        self._progress.connect(self._on_progress)
        self.finished.connect(lambda _r: self._stop_waiting(close=False))    # closed: never install later
        if info:
            self.show_result(info)
        else:
            self.check()

    # ---- helpers
    def _set_buttons(self, *specs):
        while self.buttons.count() > 1:
            w = self.buttons.takeAt(1).widget()
            if w:
                w.deleteLater()
        for text, fn, primary in specs:
            b = QPushButton(text)
            if primary:
                b.setObjectName("primary")
            b.clicked.connect(fn)
            self.buttons.addWidget(b)

    def _error(self, msg: str):
        self.title.setText("Couldn't update")
        self.text.setText(f"{msg}<br><br>You can also download the new version from the "
                          f"<a href='{updater.PAGE}'>releases page</a>.")
        self.stack.setCurrentIndex(0)
        self._set_buttons(("Try again", self.check, False), ("Close", self.reject, True))

    # ---- steps
    def check(self):
        self.title.setText("Checking for updates...")
        self.text.setText(f"You have FrameMedic {__version__}.")
        self.stack.setCurrentIndex(0)
        self._set_buttons(("Cancel", self.reject, False))
        run_job(self, updater.latest, key="latest", on_done=self.show_result, on_fail=self._error)

    def show_result(self, info: dict):
        self.info = info
        if not self.chosen and not updater.is_newer(info["version"]):
            self.title.setText("FrameMedic is up to date")
            self.text.setText(f"You have the latest version ({__version__}).")
            self.stack.setCurrentIndex(0)
            self._set_buttons(("Close", self.accept, True))
            return
        self.title.setText(f"Install FrameMedic {info['version']}" if self.chosen else
                           f"FrameMedic {info['version']} is available")
        self.kind = "setup" if (updater.install_dir() and info.get("setup_url")) else "exe"
        sz = info.get("setup_size") if self.kind == "setup" else info.get("size")
        size = f"{sz / 1024 ** 2:.0f} MB" if sz else ""
        self.text.setText(f"You have {__version__}. What's new ({size} download, "
                          f"<a href='{info['page']}'>release page</a>):")
        self.notes.setPlainText(info["notes"].strip() or "No release notes.")
        self.stack.setCurrentIndex(1)
        exe = updater.current_exe()
        if not exe:
            self.text.setText(self.text.text() + "<br><i>You're running FrameMedic from source: update with "
                                                 "git pull (or download the exe from the release page).</i>")
            self._set_buttons(("Open release page", lambda: updater.open_link(info["page"]), False),
                              ("Close", self.reject, True))
            return
        if self.chosen:
            self._set_buttons(("Cancel", self.reject, False), ("Download and install", self.start_download, True))
            return
        self._set_buttons(("Skip this version", self.skip, False), ("Later", self.reject, False),
                          ("Download and install", self.start_download, True))

    def skip(self):
        try:
            updater.skip_version(self.info["version"])
        except OSError as e:
            self._error(f"Couldn't save your choice to skip {self.info['version']}: {e}.")
            return
        self.reject()

    def start_download(self):
        self.title.setText(f"Downloading FrameMedic {self.info['version']}...")
        self.text.setText("The download is checked against its published SHA-256 checksum before anything "
                          "is replaced.")
        self.stack.setCurrentIndex(2)
        self.bar.setRange(0, 0)
        self.cancel.clear()
        self._set_buttons(("Cancel", self.cancel.set, False))
        run_job(self, lambda: updater.download(self.info, lambda d, t: self._progress.emit(d, t), self.cancel,
                                               kind=self.kind),
                key="download", on_done=self.downloaded, on_fail=self._error)

    def _on_progress(self, done, total):
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(done)
            self.bar.setFormat(f"{done / 1024 ** 2:.0f} of {total / 1024 ** 2:.0f} MB")

    def downloaded(self, path: str):
        self.new_exe = path
        self.stack.setCurrentIndex(0)
        if self.kind == "setup":
            self.title.setText("Ready to install")
            self.text.setText(f"FrameMedic {self.info['version']} has been downloaded and verified. The installer "
                              "closes FrameMedic, updates it in place and starts it again. Your settings, results "
                              "and the scheduled task are kept.")
            self._set_buttons(("Later", self.reject, False), ("Install and restart", self.install, True))
            return
        # a portable copy never replaces itself: the checked download is saved for you to swap in
        self.title.setText("Downloaded and verified")
        self.text.setText(f"FrameMedic {self.info['version']} has been downloaded and verified. A portable copy "
                          "doesn't replace itself: save it to your Downloads folder, then close FrameMedic and use "
                          "it in place of FrameMedic-Portable.exe. Your settings, results and the scheduled task "
                          "are kept (the task follows the exe's location: set it again in Settings if you move it).")
        self._set_buttons(("Close", self.reject, False), ("Save to Downloads", self.install, True))

    def _save_copy(self) -> str:
        """Save the checked download to Downloads; its path. Raises UpdateError or OSError."""
        return updater.save_verified_copy(self.new_exe, self.info["version"],
                                          "setup" if self.kind == "setup" else "app")

    def save_to_downloads(self):
        try:
            dest = self._save_copy()
        except (OSError, updater.UpdateError) as e:
            self._error(f"The download didn't pass its checks, so it wasn't saved: {e}")
            return
        open_path(os.path.dirname(dest))
        self.accept()

    def install(self):
        if self._wait_timer is not None:
            return                      # already waiting for a scan to stop
        if self.kind != "setup":
            self._install_locked()      # a portable copy only saves the checked download: no scan is in the way
            return
        if not self._try_install():
            self._scan_in_the_way()

    def _try_install(self) -> bool:
        """Install now; False (nothing done) while a scan is running, here or the nightly one."""
        if self.scan_running():
            return False
        from .. import engine
        try:
            lock = engine.RunLock()     # no scan, here or the scheduled one, from before anything is changed
            lock.__enter__()            # (going back's preparation included) until the new version is in place
        except engine.SetupError:
            return False
        try:
            self._install_locked()
        finally:
            lock.__exit__(None, None, None)
        return True

    def _scan_in_the_way(self):
        self.title.setText("A scan is running")
        self.stack.setCurrentIndex(0)
        msg = ("A scan is running (the nightly run, one started here or from a command line), so FrameMedic can't "
               "be updated right now. Stopping it is safe: its progress is saved and it carries on with the next "
               "run.")
        if self.stop_scan is None:
            self.text.setText(msg + " Stop it, then install.")
            self._set_buttons(("Close", self.reject, True))
            return
        self.text.setText(msg + " FrameMedic can stop it for you (after the checks in progress finish) and "
                                "install as soon as it has stopped.")
        self._set_buttons(("Later", self.reject, False), ("Stop the scan and install", self._stop_then_install, True))

    def _stop_then_install(self):
        if self._wait_timer is not None:
            return                      # already waiting: one wait at a time
        try:
            asked = self.stop_scan()
        except Exception as e:
            self._error(f"Couldn't stop the scan: {e}")
            return
        if asked is False and self.scan_running():
            self._error("Couldn't ask the scan to stop, so nothing was installed. If a scan is running, stop it "
                        "with Stop, then install.")
            return
        self.title.setText("Stopping the scan")
        self.text.setText("Waiting for the checks in progress to finish (the scan's progress is saved). FrameMedic "
                          f"{self.info['version']} installs as soon as the scan has stopped. If you choose "
                          "Don't install, the scan still stops; it carries on with the next run.")
        self.stack.setCurrentIndex(2)
        self.bar.setRange(0, 0)
        self._set_buttons(("Don't install", self.reject, False))
        self._waited = 0
        self._wait_timer = QTimer(self, interval=1000, timeout=self._wait_tick)
        self._wait_timer.start()

    def _wait_tick(self):
        if self._wait_timer is None:
            return                      # the wait is over (closed, or done)
        self._waited += 1
        if self.scan_running():
            if self._waited >= 60 * self.STOP_WAIT_MINUTES:
                self._stop_waiting(close=False)
                self._error(f"The scan hasn't stopped after {self.STOP_WAIT_MINUTES} minutes (it's still "
                            "stopping), so nothing was installed. Try again once it has.")
                return
            try:
                asked = self.stop_scan()    # a run that started meanwhile is asked too (one stopping isn't)
            except Exception:
                asked = None
            if asked is False and self.scan_running():
                self._stop_waiting(close=False)
                self._error("Couldn't ask the scan to stop, so nothing was installed. If a scan is running, stop it "
                            "with Stop, then install.")
            return
        self._stop_waiting(close=False)
        if not self._try_install():     # another scan started in that moment
            self._scan_in_the_way()

    def _stop_waiting(self, close: bool = True):
        if self._wait_timer is not None:
            self._wait_timer.stop()
            self._wait_timer = None
        if close:
            self.reject()

    def _install_locked(self):
        # the download is checked (held: the published file, its kind, signer and version) before anything else
        # changes, so a download that fails its checks never costs a setting or a saved key
        try:
            with updater.held(self.new_exe, "setup" if self.kind == "setup" else "app"):
                v = updater._installed_version(self.new_exe)
                if os.name == "nt" and v != self.info.get("version"):
                    raise updater.UpdateError(f"the download is {v or 'an unknown version'}, "
                                              f"not {self.info.get('version')}")
        except (OSError, updater.UpdateError) as e:
            self._error(f"The download didn't pass its checks, so nothing was changed: {e}")
            return
        undo = None
        if self.kind != "setup":
            # a portable copy: the checked download is only saved; nothing here changes (no settings, no keys).
            # Never a version before 0.3.0: it can't keep saved keys apart from another copy's
            if updater.parse_version(self.info["version"]) < updater.parse_version(updater.KEYS_APART_FROM):
                self._error(f"A portable copy can't go back to a version before {updater.KEYS_APART_FROM} (it couldn't "
                            "keep saved keys apart). Nothing was saved.")
                return
            try:
                dest = self._save_copy()
            except (OSError, updater.UpdateError) as e:
                self._error(f"The download didn't pass its checks, so it wasn't saved: {e}")
                return
            open_path(os.path.dirname(dest))
            older = self.chosen and not updater.is_newer(self.info["version"])
            self.title.setText("Saved to Downloads")
            self.text.setText(f"FrameMedic {self.info['version']} is saved as {os.path.basename(dest)}. Close "
                              "FrameMedic, then use it in place of FrameMedic-Portable.exe." +
                              (" It's an older version: set Settings > Replacement to Report only before you start "
                               "it (older versions don't know the newer safety rules)." if older else ""))
            self._set_buttons(("Close", self.accept, True))
            return
        if self.chosen and not updater.is_newer(self.info["version"]):
            # going back: older versions don't know scan-only connections, plain folders or the newer rules
            # for deleting quarantined files, so they start in Report only (they respect it), and the
            # version being left isn't offered straight back as an update
            from .. import credstore, settings as settings_mod
            if updater.parse_version(self.info["version"]) < updater.parse_version("0.3.0"):
                if separate_data_folder():
                    self._error("This copy uses its own data folder, so it can't go back to a version before 0.3.0 "
                                "(that version would read the keys of the copy you use every day).")
                    return
                try:
                    left = credstore.clear_old_names()  # versions before 0.3.0 must find no key they could misuse
                except OSError as e:
                    left = [str(e)]
                if left:
                    self._error("Couldn't remove saved keys that an older version could read, so FrameMedic "
                                "isn't going back. Try again, or remove FrameMedic's entries in Windows Credential "
                                "Manager first.")
                    return
            s = settings_mod.load()
            before_mode, before_skip = s["mode"], updater.load_state().get("skipped")

            def undo():                       # going back didn't happen: the preparation is put back
                t = settings_mod.load()
                t["mode"] = before_mode
                settings_mod.save(t)
                updater._save_state(skipped=before_skip)
            if s["mode"] != "report":
                s["mode"] = "report"
                settings_mod.save(s)
            updater.skip_version(__version__)
        if self.kind == "setup":
            try:
                updater.run_setup(self.new_exe, silent=True, restart_app=True, new_version=self.info.get("version"),
                                  allow_older=bool(undo))    # only a confirmed, prepared step back
            except (OSError, updater.UpdateError) as e:
                if undo:
                    undo()
                self._error(f"Couldn't start the installer: {e}")
                return
            self.quit_requested.emit()
            self.accept()
            return
        self._error("This copy isn't an installation, so there's no installer to run.")

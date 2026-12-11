"""Update wizard: check -> what's new -> download (verified) -> install and restart."""
from __future__ import annotations

import os
import shutil
import threading
import webbrowser

from PySide6.QtCore import Qt, Signal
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

    def __init__(self, parent=None, info: dict | None = None, scan_running=lambda: False, chosen: bool = False):
        """chosen: install this exact version even if it isn't newer (going back to an earlier one)."""
        super().__init__(parent)
        self.chosen = chosen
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
        exe = updater.current_exe()
        folder = os.path.dirname(exe)
        self.stack.setCurrentIndex(0)
        if self.kind == "setup":
            self.title.setText("Ready to install")
            self.text.setText(f"FrameMedic {self.info['version']} has been downloaded and verified. The installer "
                              "closes FrameMedic, updates it in place and starts it again. Your settings, results "
                              "and the scheduled task are kept.")
            self._set_buttons(("Later", self.reject, False), ("Install and restart", self.install, True))
            return
        if not updater.folder_writable(folder):
            self.title.setText("Downloaded and verified")
            self.text.setText(f"FrameMedic can't replace itself in {folder} (no permission to write there). "
                              "Save the new version to your Downloads folder and replace the old exe by hand, "
                              "or move FrameMedic to a folder you own.")
            self._set_buttons(("Save to Downloads", self.save_to_downloads, True), ("Close", self.reject, False))
            return
        self.title.setText("Ready to install")
        self.text.setText(f"FrameMedic {self.info['version']} has been downloaded and verified. Installing replaces "
                          f"this copy in {folder} and restarts the app. Your settings, results and the "
                          "scheduled task are kept.")
        self._set_buttons(("Later", self.reject, False), ("Install and restart", self.install, True))

    def save_to_downloads(self):
        folder = os.path.join(os.path.expanduser("~"), "Downloads")
        n, dest = 1, None
        try:
            # the same checks as installing it; the download is held (nobody can change it) and copied through
            # that hold, so the copy is exactly the checked file
            with updater.held(self.new_exe, "setup" if self.kind == "setup" else "app") as f:
                v = updater._installed_version(self.new_exe)
                if os.name == "nt" and v != self.info.get("version"):
                    raise updater.UpdateError(f"the download is {v or 'an unknown version'}, not {self.info.get('version')}")
                while dest is None and n < 1000:          # never replace a file that's already there
                    name = (f"FrameMedic-{self.info['version']}.exe" if n == 1
                            else f"FrameMedic-{self.info['version']} ({n}).exe")
                    try:
                        with open(os.path.join(folder, name), "xb") as fo:
                            for b in (f.chunks() if f else iter(lambda fi=open(self.new_exe, "rb"): fi.read(1 << 20), b"")):
                                fo.write(b)
                        dest = os.path.join(folder, name)
                    except FileExistsError:
                        n += 1
        except (OSError, updater.UpdateError) as e:
            self._error(f"The download didn't pass its checks, so it wasn't saved: {e}")
            return
        if dest is None:
            self._error("Couldn't find a free file name in Downloads.")
            return
        open_path(os.path.dirname(dest))
        self.accept()

    def install(self):
        if self.scan_running():
            self.text.setText("A scan is running. Stop it first (its progress is saved), then install.")
            return
        from .. import engine
        try:
            lock = engine.RunLock()     # no scan, here or the scheduled one, from before anything is changed
            lock.__enter__()            # (going back's preparation included) until the new version is in place
        except engine.SetupError:
            self._error("A scan is running. Stop it first (its progress is saved), then install.")
            return
        try:
            self._install_locked()
        finally:
            lock.__exit__(None, None, None)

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
                                  allow_older=bool(self.chosen))
            except (OSError, updater.UpdateError) as e:
                if undo:
                    undo()
                self._error(f"Couldn't start the installer: {e}")
                return
            self.quit_requested.emit()
            self.accept()
            return
        try:
            updater.apply(self.new_exe, updater.current_exe(), expected_sha=updater.started_sha(),
                          new_version=self.info.get("version"), allow_older=bool(self.chosen))
        except (OSError, updater.UpdateError) as e:
            if undo:
                undo()
            self._error(f"Installing failed and nothing was changed: {e}")
            # only a download that passed every check, which just couldn't be put in place here, is offered
            if isinstance(e, updater.PublishError) and self.new_exe and os.path.exists(self.new_exe):
                self._set_buttons(("Save to Downloads", self.save_to_downloads, True), ("Close", self.reject, False))
            return
        self.restart_requested.emit(updater.current_exe())
        self.accept()

"""First-time setup: libraries, what happens to broken files, quarantine, schedule, decoding device, tools.

Shown once on a fresh install (no library folders yet); it can be run again from Settings > App.
Nothing here changes a file: the defaults are report-only, and a scheduled run only checks."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QPushButton, QRadioButton, QSpinBox, QTimeEdit, QVBoxLayout, QWizard,
                               QWizardPage)

from .. import APP_NAME, credstore, gpu, proc, settings as settings_mod
from .widgets import confirm, error
from .worker import run_job

P_WELCOME, P_LIBS, P_NOARR, P_MODE, P_QUAR, P_SCHED, P_DEVICE, P_TOOLS, P_FINISH = range(9)


def _note(text: str, muted: bool = True, rich: bool = False) -> QLabel:
    lb = QLabel(text)
    lb.setWordWrap(True)
    if muted:
        lb.setObjectName("muted")
    if rich:
        lb.setTextFormat(Qt.RichText)
        lb.setOpenExternalLinks(True)
    return lb


def _indented(w, px: int = 26):
    row = QHBoxLayout()
    row.setContentsMargins(px, 0, 0, 0)
    row.addWidget(w, 1)
    return row


class _Page(QWizardPage):
    """A page with the app's own heading style (QWizard's title area looks different on every page)."""

    def __init__(self, title: str, subtitle: str = ""):
        super().__init__()
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(8, 4, 8, 4)
        self.lay.setSpacing(10)
        t = QLabel(title)
        t.setObjectName("pageTitle")
        self.lay.addWidget(t)
        if subtitle:
            self.lay.addWidget(_note(subtitle))
        self.lay.addSpacing(4)


class WelcomePage(_Page):
    def __init__(self):
        super().__init__(f"Welcome to {APP_NAME}")
        self.lay.addWidget(_note(
            f"{APP_NAME} checks your videos for damage: files that won't play, are cut short, or have changed "
            "since they were last checked.", muted=False))
        self.lay.addWidget(_note(
            "It starts in Report-only mode. It only reads your files and lists what it finds; nothing is moved, "
            "deleted or replaced until you choose to turn that on.", muted=False))
        self.lay.addWidget(_note("This takes about a minute. Every choice can be changed later in Settings."))
        self.lay.addStretch(1)


class LibrariesPage(_Page):
    def __init__(self):
        super().__init__("Your libraries", "What should be checked? Add Sonarr or Radarr to have broken files "
                                           "replaced automatically later, or just folders to check.")
        self.list = QListWidget()
        self.list.setMinimumHeight(150)
        self.list.setSelectionMode(QListWidget.NoSelection)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        for text, fn in (("Add Sonarr...", lambda: self._add("sonarr")), ("Add Radarr...", lambda: self._add("radarr")),
                         ("Import from Kometa...", self._kometa), ("Add a folder...", self._folder)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        self.lay.addLayout(row)
        self.lay.addWidget(_note("A folder without Sonarr or Radarr is checked and reported, but FrameMedic can't "
                                 "get a new copy of a broken file there."))

    def initializePage(self):
        self.refresh()

    def refresh(self):
        s = settings_mod.load()
        self.list.clear()
        for c in s["connections"]:
            kind = c["kind"].capitalize()
            notes = ([kind] if c["name"].lower() != c["kind"] else []) + \
                ([] if settings_mod.connected(c) else ["not connected: checked and reported only"])
            self.list.addItem(c["name"] + (f" ({', '.join(notes)})" if notes else ""))
            for lib in c.get("libraries", []):
                if lib.get("enabled", True):
                    self.list.addItem(f"      {lib.get('local') or lib['path']}")
        for f in s.get("folders", []):
            self.list.addItem(f"Folder: {f['path']}")
        if not self.list.count():
            self.list.addItem("Nothing yet.")
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        return bool(settings_mod.library_roots(settings_mod.load()))

    def _add(self, kind):
        from .page_connections import ConnectionDialog
        d = ConnectionDialog(settings_mod.new_connection(kind), self)
        if d.exec():
            s = settings_mod.load()
            s["connections"].append(d.conn)
            settings_mod.save(s)
        self.refresh()

    def _kometa(self):
        from .page_connections import import_kometa_dialog
        import_kometa_dialog(self)
        self.refresh()

    def _folder(self):
        p = QFileDialog.getExistingDirectory(self, "Library folder to check")
        if not p:
            return
        p = os.path.normpath(p)
        s = settings_mod.load()
        why = settings_mod.folder_overlap(s, p)
        if why:
            error(self, "Folder", why)
            return
        s.setdefault("folders", []).append({"path": p, "enabled": True})
        settings_mod.save(s)
        self.refresh()


class NoArrPage(_Page):
    def __init__(self):
        super().__init__("Folders without Sonarr or Radarr")
        self.text = _note("", muted=False)
        self.lay.addWidget(self.text)
        self.lay.addWidget(_note("When a broken file is found there (only once you turn on Auto-replace):",
                                 muted=False))
        self.report = QRadioButton("Report it only (recommended)")
        self.hold = QRadioButton("Hold it in quarantine")
        g = QButtonGroup(self)
        g.addButton(self.report)
        g.addButton(self.hold)
        self.lay.addWidget(self.report)
        self.lay.addLayout(_indented(_note("It's listed so you can replace it yourself. Nothing is moved.")))
        self.lay.addWidget(self.hold)
        self.lay.addLayout(_indented(_note("It's moved out of the library into quarantine and kept until you restore "
                                           "it or deal with it yourself. Never deleted.")))
        self.lay.addStretch(1)

    def initializePage(self):
        s = settings_mod.load()
        roots = settings_mod.unlinked_roots(s)
        shown = "\n".join(f"  • {r}" for r in roots[:6]) + (f"\n  and {len(roots) - 6} more" if len(roots) > 6 else "")
        self.text.setText(f"FrameMedic can't replace files in these folders, because they aren't connected to Sonarr "
                          f"or Radarr:\n{shown}")
        (self.hold if s["replace"].get("without_arr") == "quarantine" else self.report).setChecked(True)


class ModePage(_Page):
    def __init__(self):
        super().__init__("When a file is broken")
        self.report = QRadioButton("Report only (recommended to start)")
        self.replace = QRadioButton("Auto-replace")
        g = QButtonGroup(self)
        g.addButton(self.report)
        g.addButton(self.replace)
        self.lay.addWidget(self.report)
        self.lay.addLayout(_indented(_note("Find problems and list them. Nothing is changed.")))
        self.lay.addWidget(self.replace)
        self.replace_note = _note("")
        self.lay.addLayout(_indented(self.replace_note))
        self.lay.addStretch(1)

    def _hold(self) -> bool:
        w = self.wizard()
        return bool(w and w.hasVisitedPage(P_NOARR) and w.page(P_NOARR).hold.isChecked())

    def initializePage(self):
        s = settings_mod.load()
        linked = [c for c in s["connections"] if settings_mod.connected(c)
                  and credstore.connection_key_for(c["id"], c.get("url", ""))[1] == "ok"]
        hold = self._hold()
        self.replace.setEnabled(bool(linked) or hold)
        notes = []
        if linked:
            notes.append("A broken file is checked again first. If the damage is confirmed, it's moved to quarantine "
                         "and Sonarr/Radarr download a new copy. The old copy is deleted only after the new one has "
                         f"passed its own check and the quarantine period ({s['replace']['quarantine_days']} days) "
                         "is over.")
        if hold:
            notes.append("Broken files in folders without Sonarr or Radarr are moved to quarantine and kept there; "
                         "they're never deleted.")
        if not notes:
            notes.append("Needs a Sonarr or Radarr connection with its API key, or holding broken files in "
                         "quarantine (previous page).")
        self.replace_note.setText(" ".join(notes))
        (self.replace if s["mode"] == "replace" and self.replace.isEnabled() else self.report).setChecked(True)

    def validatePage(self) -> bool:
        if self.replace.isChecked() and settings_mod.load()["mode"] != "replace":
            return confirm(self, "Turn on auto-replace",
                           "From now on, broken files whose damage is confirmed are moved to quarantine (and, where "
                           "Sonarr/Radarr are connected, new copies downloaded), up to 5 per run. Turn it on?",
                           "Turn on")
        return True


class QuarantinePage(_Page):
    def __init__(self):
        super().__init__("Quarantine", "Where broken files are moved before anything is deleted, and for how long "
                                       "they're kept.")
        self.drive = QRadioButton("A FrameMedic-quarantine folder at the top of each library's drive (recommended)")
        self.folder = QRadioButton("One folder I choose")
        g = QButtonGroup(self)
        g.addButton(self.drive)
        g.addButton(self.folder)
        self.lay.addWidget(self.drive)
        self.lay.addLayout(_indented(_note("Moving a file there is instant and needs no extra space.")))
        self.lay.addWidget(self.folder)
        self.path = QLineEdit()
        browse = QPushButton("Browse...")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.setContentsMargins(26, 0, 0, 0)
        row.addWidget(self.path, 1)
        row.addWidget(browse)
        self.lay.addLayout(row)
        self.lay.addLayout(_indented(_note("Files from other drives are copied there, checked, and only then removed "
                                           "from the library. Needs room for them.")))
        self.folder.toggled.connect(lambda on: (self.path.setEnabled(on), browse.setEnabled(on)))
        self.days = QSpinBox()
        self.days.setRange(0, 3650)
        self.days.setFixedWidth(90)
        drow = QHBoxLayout()
        drow.addWidget(QLabel("Keep quarantined files for"))
        drow.addWidget(self.days)
        drow.addWidget(QLabel("days after the new copy passed its check"))
        drow.addStretch(1)
        self.lay.addSpacing(6)
        self.lay.addLayout(drow)
        self.lay.addStretch(1)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Quarantine folder")
        if d:
            self.path.setText(os.path.normpath(d))

    def initializePage(self):
        rc = settings_mod.load()["replace"]
        (self.folder if rc.get("quarantine_location") == "folder" else self.drive).setChecked(True)
        self.path.setText(rc.get("quarantine_folder") or "")
        self.path.setEnabled(self.folder.isChecked())
        self.days.setValue(int(rc.get("quarantine_days", 14)))

    def validatePage(self) -> bool:
        if self.folder.isChecked():
            why = settings_mod.quarantine_folder_problem(settings_mod.load(), self.path.text().strip())
            if why:
                error(self, "Quarantine folder", why)
                return False
        return True


class SchedulePage(_Page):
    def __init__(self):
        super().__init__("When to check", "Checks run at low priority and pause while Plex, Jellyfin or Emby is transcoding.")
        self.on = QCheckBox("Check automatically every day")
        self.lay.addWidget(self.on)
        self.start = QTimeEdit()
        self.start.setDisplayFormat("HH:mm")
        self.end_on = QCheckBox("Stop at")
        self.end = QTimeEdit()
        self.end.setDisplayFormat("HH:mm")
        row = QHBoxLayout()
        row.setContentsMargins(26, 0, 0, 0)
        row.addWidget(QLabel("Start at"))
        row.addWidget(self.start)
        row.addSpacing(16)
        row.addWidget(self.end_on)
        row.addWidget(self.end)
        row.addStretch(1)
        self.lay.addLayout(row)
        self.lay.addLayout(_indented(_note("Unfinished work pauses at the stop time and continues the next day. "
                                           "Uses a Windows scheduled task.")))
        self.on.toggled.connect(self._enable)
        self.end_on.toggled.connect(self._enable)
        self.lay.addStretch(1)

    def _enable(self, *_):
        on = self.on.isChecked()
        for w in (self.start, self.end_on):
            w.setEnabled(on)
        self.end.setEnabled(on and self.end_on.isChecked())

    def initializePage(self):
        sch = settings_mod.load()["schedule"]
        self.on.setChecked(bool(sch.get("enabled")))          # automatic runs are your choice, never preset
        self.start.setTime(QTime.fromString(sch.get("start_at") or "01:00", "HH:mm"))
        self.end_on.setChecked(bool(sch.get("end_at")) or not sch.get("enabled"))
        self.end.setTime(QTime.fromString(sch.get("end_at") or "07:00", "HH:mm"))
        self._enable()


class DevicePage(_Page):
    def __init__(self):
        super().__init__("Decoding", "Checking a file means decoding samples of it. A graphics card (GPU) does "
                                     "that with much less CPU.")
        self.combo = QComboBox()
        self.combo.setMinimumWidth(320)
        row = QHBoxLayout()
        row.addWidget(QLabel("Decode video on"))
        row.addWidget(self.combo)
        row.addStretch(1)
        self.lay.addLayout(row)
        self.lay.addWidget(_note("If the GPU can't decode a file, that file is decoded on the CPU automatically."))
        self.lay.addStretch(1)

    def initializePage(self):
        c = settings_mod.load()["checks"]
        self.combo.clear()
        for val, text in gpu.choices():
            self.combo.addItem(text, val)
        want = f"{c.get('hwaccel') or ''}|{c.get('hwaccel_device') or ''}" if c.get("hwaccel") else "|"
        gpus = gpu.adapters()
        if not settings_mod.load()["ui"].get("setup_done") and len(gpus) > 1 and not c.get("hwaccel_device"):
            want = f"d3d11va|{max(gpus, key=lambda a: a['vram_mb'])['label']}"     # the strongest card
        i = self.combo.findData(want)
        self.combo.setCurrentIndex(i if i >= 0 else 1)


class ToolsPage(_Page):
    def __init__(self):
        super().__init__("Tools", "FrameMedic uses two free tools to read your videos and drives.")
        self.status = _note("Checking...", muted=False, rich=True)
        self.lay.addWidget(self.status)
        self.lay.addWidget(_note(
            "Get <a href='https://ffmpeg.org/download.html'>FFmpeg</a> and "
            "<a href='https://www.smartmontools.org/wiki/Download'>smartmontools</a>, or with winget: "
            "<b>winget install Gyan.FFmpeg</b> and <b>winget install smartmontools.smartmontools</b>. If they're "
            "installed somewhere unusual, set their location in Settings > App > Tools.", rich=True))
        self.again = QPushButton("Check again")
        self.again.clicked.connect(self.check)
        row = QHBoxLayout()
        row.addWidget(self.again)
        row.addStretch(1)
        self.lay.addLayout(row)
        self.lay.addStretch(1)

    def initializePage(self):
        self.check()

    def check(self):
        self.status.setText("Checking...")

        def done(rep):
            lines = []
            for name, need in (("ffmpeg", "required"), ("ffprobe", "required, comes with FFmpeg"),
                               ("smartctl", "for drive health, from smartmontools")):
                r = rep[name]
                lines.append(f"✓ <b>{name}</b> found" if r["path"] else
                             f"✗ <b>{name}</b> not found ({need})")
            self.status.setText("<br>".join(lines))

        run_job(self, proc.tool_report, settings_mod.load()["tools"], key="wizard-tools", busy=self.again,
                on_done=done, on_fail=lambda e: self.status.setText(f"Couldn't check: {e}"))


class FinishPage(_Page):
    def __init__(self):
        super().__init__("Ready")
        self.summary = _note("", muted=False)
        self.lay.addWidget(self.summary)
        self.scan = QCheckBox("Start a quick check of every file now")
        self.scan.setChecked(True)
        self.lay.addWidget(self.scan)
        self.lay.addLayout(_indented(_note("It reads each file's header, which finds the obviously broken ones within "
                                           "hours. Deeper checks follow in later runs.")))
        self.lay.addStretch(1)

    def initializePage(self):
        w = self.wizard()
        s = w.collect()
        n = len(settings_mod.library_roots(s))
        mode = "Auto-replace" if s["mode"] == "replace" else "Report only: nothing is changed"
        when = (f"every day from {s['schedule']['start_at']}" + (f" to {s['schedule']['end_at']}"
                                                                if s["schedule"]["end_at"] else "")
                if s["schedule"]["enabled"] else "only when you press Run now")
        q = (s["replace"]["quarantine_folder"] if s["replace"]["quarantine_location"] == "folder"
             else "FrameMedic-quarantine on each library's drive")
        dev = w.page(P_DEVICE).combo.currentText()
        self.summary.setText(f"• {n} library folder{'s' if n != 1 else ''}\n• Mode: {mode}\n"
                             f"• Quarantine: {q}\n• Checks run {when}\n• Decoding: {dev}")


class SetupWizard(QWizard):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} setup")
        self.setWizardStyle(QWizard.ClassicStyle)
        self.setOption(QWizard.NoBackButtonOnStartPage, True)
        self.resize(720, 520)
        for pid, page in ((P_WELCOME, WelcomePage()), (P_LIBS, LibrariesPage()), (P_NOARR, NoArrPage()),
                          (P_MODE, ModePage()), (P_QUAR, QuarantinePage()), (P_SCHED, SchedulePage()),
                          (P_DEVICE, DevicePage()), (P_TOOLS, ToolsPage()), (P_FINISH, FinishPage())):
            self.setPage(pid, page)
        self.setStartId(P_WELCOME)
        for which, text in ((QWizard.NextButton, "Next >"), (QWizard.FinishButton, "Finish")):
            btn = QPushButton(text)          # our own buttons, so they're styled as primary from the start
            btn.setObjectName("primary")
            self.setButton(which, btn)

    def nextId(self) -> int:
        cur = self.currentId()
        if cur == P_LIBS:
            return P_NOARR if settings_mod.unlinked_roots(settings_mod.load()) else P_MODE
        return super().nextId()

    def collect(self) -> dict:
        """Settings with the choices made here (libraries are already saved as they're added)."""
        s = settings_mod.load()
        p = self.page
        if self.hasVisitedPage(P_NOARR):
            s["replace"]["without_arr"] = "quarantine" if p(P_NOARR).hold.isChecked() else "report"
        s["mode"] = "replace" if p(P_MODE).replace.isChecked() else "report"
        q = p(P_QUAR)
        s["replace"]["quarantine_location"] = "folder" if q.folder.isChecked() else "drive"
        s["replace"]["quarantine_folder"] = os.path.normpath(q.path.text().strip()) if q.path.text().strip() else ""
        s["replace"]["quarantine_days"] = q.days.value()
        sc = p(P_SCHED)
        s["schedule"].update(enabled=sc.on.isChecked(), start_at=sc.start.time().toString("HH:mm"),
                             end_at=sc.end.time().toString("HH:mm") if sc.end_on.isChecked() else "")
        method, _, dev = (p(P_DEVICE).combo.currentData() or "|").partition("|")
        s["checks"]["hwaccel"], s["checks"]["hwaccel_device"] = method, dev
        s["ui"]["setup_done"] = True
        return s

    def start_scan_requested(self) -> bool:
        return self.page(P_FINISH).scan.isChecked()


def needed(s: dict) -> bool:
    """A fresh install: never set up and nothing to scan yet. Existing users are never sent through it."""
    return not s["ui"].get("setup_done") and not settings_mod.library_roots(s)

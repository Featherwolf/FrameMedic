from __future__ import annotations

import os

from PySide6.QtCore import QTime, Signal, Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QGridLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QRadioButton,
                               QSpinBox, QTabWidget, QTimeEdit, QVBoxLayout, QWidget)

from .. import proc, scheduler, settings as settings_mod
from . import theme
from .widgets import InfoHint, confirm, error, info, page_header, page_scroll
from .worker import run_job

# (section, key, kind, label, help, extra)
SPEC = {
    "Checks": [
        ("checks", "deep_segments", "int", "Samples per file", "Short segments decoded across each file, plus one near the end.", (1, 60)),
        ("checks", "deep_segments_new", "int", "Samples per new file", "Recently added files get a closer look.", (1, 120)),
        ("checks", "segment_seconds", "int", "Seconds per sample", "How long each decoded sample is.", (2, 60)),
        ("checks", "new_file_days", "int", "A file counts as new for (days)", "New files are checked first.", (0, 365)),
        ("checks", "min_file_age_minutes", "int", "Skip files changed in the last (minutes)", "They may still be importing.", (0, 1440)),
        ("checks", "hwaccel", "combo", "GPU decoding", "Much less CPU. Falls back to the CPU automatically.",
         [("d3d11va", "On (Direct3D 11)"), ("dxva2", "On (DXVA2, older GPUs)"), ("", "Off (CPU only)")]),
        ("checks", "hwaccel_min_height", "int", "Use the GPU from this video height", "Smaller video is faster on the CPU.", (0, 4320)),
        ("checks", "decode_threads", "int", "CPU threads per check", "Only used when a file is decoded on the CPU.", (1, 16)),
    ],
    "Tolerances": [
        ("thresholds", "deep_errors_corrupt", "int", "Decode errors that mean corrupt", "Across all samples of a file. Clean files score 0-6.", (1, 10000)),
        ("thresholds", "deep_errors_suspect", "int", "Decode errors that mean suspect", "Suspect files are reported, never replaced automatically.", (1, 10000)),
        ("thresholds", "min_frame_ratio", "float", "Minimum share of frames per sample", "Below this, a sample counts as damaged.", (0.05, 1.0)),
        ("thresholds", "audio_errors_forgiven_per_segment", "int", "Audio errors forgiven per sample", "Audio decoders complain once or twice right after a jump.", (0, 20)),
        ("thresholds", "min_duration_seconds", "int", "Minimum duration (seconds)", "Shorter (or no duration) means corrupt.", (0, 3600)),
        ("thresholds", "require_audio", "bool", "A file without audio is corrupt", "Otherwise it's only suspect.", None),
        ("thresholds", "ignore_patterns", "lines", "Ignore these ffmpeg messages", "One per line; harmless messages that aren't counted.", None),
    ],
    "Replacement": [
        ("replace", "max_per_run", "int", "Files replaced per run", "At most this many corrupt files are replaced in one run; the rest wait for the next. 0 = none.", (0, 1000)),
        ("replace", "abort_if_new_corrupt_over", "int", "Safety brake: new corrupt files in one run", "If a run finds more than this many new corrupt files (usually a drive or mount problem), replacements pause until you release the brake on the dashboard.", (1, 100000)),
        ("replace", "min_age_hours", "int", "Don't replace files changed in the last (hours)", "Gives a fresh download time to settle before it can be replaced.", (0, 720)),
        ("replace", "max_strikes", "int", "Give up after this many bad copies", "The bad release is blocklisted after the first repeat.", (1, 10)),
        ("replace", "replacement_timeout_hours", "int", "Flag if no replacement arrives within (hours)", "The replacement is then listed under Needs attention.", (1, 2000)),
        ("replace", "quarantine_days", "int", "Keep quarantined files for (days)", "After a good replacement passed its own check.", (0, 3650)),
    ],
    "Silent corruption (checksums)": [
        ("fingerprint", "enabled", "bool", "Keep a checksum of every file that passed its checks",
         "A SHA-256 fingerprint, taken once and re-verified later. Reads each file in full, gradually, at low priority.", None),
        ("fingerprint", "verify_days", "int", "Re-verify checksums every (days)", "0 = never re-verify.", (0, 3650)),
        ("fingerprint", "changed_verdict", "combo", "A changed checksum on an unmodified file is",
         "Silent corruption (bitrot): the content changed although nothing modified the file.",
         [("suspect", "Suspect (report only)"), ("corrupt", "Corrupt (replace automatically)")]),
    ],
    "Content checks": [
        ("content", "detect_black", "bool", "Flag a black picture", "When the picture is black in most samples.", None),
        ("content", "detect_frozen", "bool", "Flag a frozen picture", "When the picture doesn't change in most samples.", None),
        ("content", "detect_silence", "bool", "Flag silent audio", "When the audio is silent in most samples.", None),
        ("content", "share", "float", "Share of samples that must be affected", "One black or quiet sample is normal (fades, credits).", (0.2, 1.0)),
        ("runtime", "enabled", "bool", "Compare length with the expected runtime", "Uses the runtime Sonarr/Radarr know for each series or movie. Catches samples, trailers and cut-off copies.", None),
        ("runtime", "suspect_below", "float", "Suspect below this share of the runtime", "0.50 = shorter than half the expected runtime.", (0.05, 1.0)),
        ("runtime", "corrupt_below", "float", "Corrupt below this share of the runtime", "0.25 = shorter than a quarter of the expected runtime.", (0.0, 1.0)),
        ("checks", "zero_blocks_sampled", "int", "Blocks read to spot zero-filled data", "Part of the quick check. Finds unwritten data from incomplete downloads or copies. 0 = off.", (0, 256)),
    ],
    "Junk & leftovers": [
        ("junk", "enabled", "bool", "Look for junk and leftovers in library folders",
         "Programs, shortcuts, partial downloads and leftover archives. Nothing is deleted or moved automatically.", None),
    ],
    "Window & tips": [
        ("ui", "close_to_tray", "bool", "Keep running in the notification area when the window is closed",
         "Scans carry on in the background. Right-click the FrameMedic icon near the clock to open it or quit. "
         "When off, closing the window quits FrameMedic (after asking, if a scan is running).", None),
        ("ui", "show_tips", "bool", "Show tips in the Setup check",
         "Suggestions for getting more out of FrameMedic. Problems and warnings are always shown.", None),
    ],
    "Updates": [
        ("updates", "check_on_start", "bool", "Check for new versions at start-up",
         "At most once a day, from the project's GitHub releases. Nothing is installed without asking.", None),
    ],
    "Re-checking": [
        ("recheck", "suspect_days", "int", "Re-check suspect files every (days)", "0 = never.", (0, 3650)),
        ("recheck", "ok_days", "int", "Re-check OK files every (days)", "New random sample points each time. 0 = never.", (0, 3650)),
    ],
    "Performance": [
        ("schedule", "workers", "int", "Files checked at once", "2 is gentle on spinning disks.", (1, 16)),
        ("schedule", "priority", "combo", "Priority", "Windows priority of the checks, so the PC stays responsive.", [("below_normal", "Below normal (recommended)"), ("idle", "Idle (slowest)")]),
        ("schedule", "pause_while_plex_transcoding", "bool", "Pause while Plex is transcoding", "Needs the Plex connection.", None),
    ],
    "Drive health": [
        ("smart", "enabled", "bool", "Check drive health at the start of each run", "Reads SMART data with smartctl, or Windows' own disk health without it.", None),
        ("smart", "pause_replacements_if_failing", "bool", "Pause replacements if a disk reports failing", "A failing disk can make good files look corrupt.", None),
    ],
}


TABS = [
    ("General", ["Window & tips", "Performance", "Updates"]),
    ("Checks", ["Checks", "Content checks", "Tolerances", "Re-checking"]),
    ("Replacement", ["Replacement", "Junk & leftovers"]),
    ("Integrity", ["Silent corruption (checksums)", "Drive health"]),
]
LABEL_W = 280
FIELD_W = 110          # number fields all the same width          # one label column for every section, so fields line up


class Section(QGroupBox):
    """A titled box with an aligned label column; descriptions sit behind (i) hints."""

    def __init__(self, title: str):
        super().__init__(title.replace("&", "&&"))      # a single & would turn into a keyboard shortcut
        self.grid = QGridLayout(self)
        self.grid.setColumnMinimumWidth(0, LABEL_W)
        self.grid.setColumnStretch(2, 1)
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(8)
        self.grid.setContentsMargins(14, 8, 14, 10)
        self.rows = 0

    def add(self, label: str, field, hint: str = "", expand: bool = False):
        lb = QLabel(label)            # an empty one too: keeps every section's fields in the same place
        lb.setWordWrap(True)
        lb.setFixedWidth(LABEL_W)
        self.grid.addWidget(lb, self.rows, 0, Qt.AlignVCenter)
        box = QHBoxLayout()
        box.setSpacing(6)
        if isinstance(field, QWidget):
            box.addWidget(field, 1 if expand else 0)
        else:
            box.addLayout(field, 1 if expand else 0)
        if hint:
            box.addWidget(InfoHint(hint), 0, Qt.AlignVCenter)
        if not expand:
            box.addStretch(1)
        self.grid.addLayout(box, self.rows, 1, 1, 2)
        self.rows += 1
        return box


class SettingsPage(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.widgets: dict[tuple[str, str], QWidget] = {}
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(24, 20, 24, 16)
        lay.setSpacing(4)
        lay.addWidget(page_header("Settings", "Changes apply from the next run. Point at an \u24d8 for details."))
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        lay.addWidget(self.tabs, 1)
        pages = {}
        for name in ("General", "Checks", "Replacement", "Integrity", "Tools"):
            inner_tab = QWidget()
            tl = QVBoxLayout(inner_tab)
            tl.setContentsMargins(0, 12, 8, 12)
            tl.setSpacing(10)
            pages[name] = tl
            self.tabs.addTab(page_scroll(inner_tab), name)

        # --- General: mode and active hours first
        g = Section("Mode")
        self.r_report = QRadioButton("Report only")
        self.r_replace = QRadioButton("Auto-replace")
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.r_report)
        self.mode_group.addButton(self.r_replace)
        for r in (self.r_report, self.r_replace):
            r.setMinimumWidth(r.sizeHint().width() + 16)      # the styled indicator needs a little more room
        g.add("", self.r_report, "Find and list problems; change nothing.")
        g.add("", self.r_replace, "Move corrupt files to a quarantine folder and have Sonarr/Radarr download new "
                                  "copies, within the limits on the Replacement tab.")
        pages["General"].addWidget(g)

        g = Section("FrameMedic active hours")
        self.sched_on = QCheckBox("Run automatically every day")
        g.add("", self.sched_on, "Creates a Windows scheduled task that starts FrameMedic at the start time, and "
                                 "again when you log in if a run was cut short by a restart.")
        self.start_at = QTimeEdit()
        self.start_at.setDisplayFormat("HH:mm")
        self.start_at.setFixedWidth(FIELD_W)
        g.add("Start at", self.start_at)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.end_on = QCheckBox("")
        self.end_at = QTimeEdit()
        self.end_at.setDisplayFormat("HH:mm")
        self.end_at.setFixedWidth(FIELD_W)
        row.addWidget(self.end_on)
        row.addWidget(self.end_at)
        g.add("Stop at (optional)", row,
              "When the end time is reached, checks in progress get a few minutes to finish (or are left for next "
              "time), a replacement in progress is always completed or undone, and the rest continues at the next "
              "start. The window can cross midnight, e.g. 22:00 to 06:00. If the PC restarts during active hours, "
              "the run picks up again when you log in.")
        self.hours_desc = QLabel("")
        self.hours_desc.setObjectName("muted")
        self.hours_desc.setWordWrap(True)
        g.add("", self.hours_desc, expand=True)
        self.grace = QSpinBox()
        self.grace.setRange(0, 60)
        self.grace.setFixedWidth(FIELD_W)
        g.add("Let checks in progress finish for (minutes)", self.grace,
              "After the end time, checks already running get this long to finish before they're stopped.")
        self.logged_off = QCheckBox("Also run when nobody is logged in")
        g.add("", self.logged_off, "Needs the app to be started as administrator once, when you save.")
        self.task_status = QLabel("")
        self.task_status.setObjectName("muted")
        self.task_status.setWordWrap(True)
        g.add("Scheduled task", self.task_status, expand=True)
        for w in (self.start_at, self.end_at):
            w.timeChanged.connect(self._update_desc)
        self.end_on.toggled.connect(self._update_desc)
        pages["General"].addWidget(g)

        # --- the sections from SPEC, on their tabs
        tab_of = {sec: tab for tab, secs in TABS for sec in secs}
        self.sections = {}
        for title, fields in SPEC.items():
            g = Section(title)
            self.sections[title] = g
            for sec, key, kind, label, help_, extra in fields:
                w = self._make(kind, extra)
                self.widgets[(sec, key)] = w
                if kind == "bool":
                    w.setText(label)
                    g.add("", w, help_)
                else:
                    g.add(label, w, help_, expand=(kind == "lines"))
            pages[tab_of.get(title, "General")].addWidget(g)

        self.restore_tips = QPushButton("Show dismissed tips again")
        self.restore_tips.clicked.connect(self._restore_tips)
        self.sections["Window & tips"].add("", self.restore_tips)

        # --- Tools
        g = Section("Tools")
        self.tools_group = g
        note = QLabel("Required. Download <a href='https://ffmpeg.org/download.html'>FFmpeg</a> and "
                      "<a href='https://www.smartmontools.org/wiki/Download'>smartmontools</a>, then leave a box "
                      "empty to find the tool automatically.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        note.setTextFormat(Qt.RichText)
        note.setOpenExternalLinks(True)
        g.add("", note, "FrameMedic needs FFmpeg (ffmpeg and ffprobe) and smartmontools (smartctl); neither is "
                        "included. With winget: 'winget install Gyan.FFmpeg' and 'winget install "
                        "smartmontools.smartmontools'. They're found automatically on PATH and in the usual install "
                        "folders. If yours are somewhere else, enter the program or the folder it's in (e.g. "
                        "C:\\ffmpeg or C:\\ffmpeg\\bin), then press Recheck.", expand=True)
        self.tool_edits = {}
        for name in ("ffmpeg", "ffprobe", "smartctl"):
            e = QLineEdit()
            e.setPlaceholderText("find automatically")
            b = QPushButton("Browse...")
            b.setToolTip(f"Pick {name}.exe")
            b.clicked.connect(lambda _=False, n=name, ed=e: self._browse(n, ed))
            fb = QPushButton("Folder...")
            fb.setToolTip(f"Pick the folder that contains {name}.exe")
            fb.clicked.connect(lambda _=False, n=name, ed=e: self._browse_folder(n, ed))
            st = QLabel("")
            st.setObjectName("muted")
            st.setWordWrap(True)
            r = QHBoxLayout()
            r.addWidget(e, 1)
            r.addWidget(b)
            r.addWidget(fb)
            g.add(name, r, expand=True)
            g.add("", st, expand=True)
            self.tool_edits[name] = (e, st)
        rc = QPushButton("Recheck")
        rc.setObjectName("primary")
        rc.setToolTip("Save these locations and check that each tool runs")
        rc.clicked.connect(self.recheck_tools)
        g.add("", rc)
        pages["Tools"].addWidget(g)
        for tl in pages.values():
            tl.addStretch(1)

        row = QHBoxLayout()
        save = QPushButton("Save settings")
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        reset = QPushButton("Restore defaults")
        reset.clicked.connect(self.reset)
        row.addStretch(1)
        row.addWidget(reset)
        row.addWidget(save)
        lay.addSpacing(6)
        lay.addLayout(row)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(inner)

    @staticmethod
    def _make(kind, extra):
        if kind == "int":
            w = QSpinBox()
            w.setRange(*extra)
            w.setFixedWidth(FIELD_W)
        elif kind == "float":
            w = QDoubleSpinBox()
            w.setRange(*extra)
            w.setSingleStep(0.05)
            w.setDecimals(2)
            w.setFixedWidth(FIELD_W)
        elif kind == "bool":
            w = QCheckBox()
        elif kind == "combo":
            w = QComboBox()
            for val, text in extra:
                w.addItem(text, val)
            w.setFixedWidth(260)
        elif kind == "time":
            w = QTimeEdit()
            w.setDisplayFormat("HH:mm")
            w.setMaximumWidth(100)
        else:
            w = QPlainTextEdit()
            w.setMinimumHeight(120)
        return w

    def _browse(self, name, edit):
        p, _ = QFileDialog.getOpenFileName(self, f"Find {name}", "", f"{name}.exe (*.exe);;Programs (*.exe)")
        if not p:
            return
        edit.setText(os.path.normpath(p))
        # ffmpeg and ffprobe belong together: fill in the other one from the same folder
        other = {"ffmpeg": "ffprobe", "ffprobe": "ffmpeg"}.get(name)
        if other:
            sib = proc.sibling(p, other)
            oe = self.tool_edits[other][0]
            if sib and not oe.text().strip():
                oe.setText(os.path.normpath(sib))

    def _browse_folder(self, name, edit):
        d = QFileDialog.getExistingDirectory(self, f"Folder that contains {name}.exe")
        if not d:
            return
        d = os.path.normpath(d)
        if not proc.resolve_configured(name, d):
            error(self, "Tools", f"{name}.exe isn't in {d} (or its 'bin' folder).")
            return
        edit.setText(d)
        other = {"ffmpeg": "ffprobe", "ffprobe": "ffmpeg"}.get(name)
        if other and proc.resolve_configured(other, d) and not self.tool_edits[other][0].text().strip():
            self.tool_edits[other][0].setText(d)

    def focus_tools(self):
        """Open the Tools tab (from the dashboard's missing-tool error)."""
        self.tabs.setCurrentIndex(self.tabs.count() - 1)
        self.tool_edits["ffmpeg"][0].setFocus()

    def reload(self):
        s = settings_mod.load()
        (self.r_replace if s["mode"] == "replace" else self.r_report).setChecked(True)
        sch = s["schedule"]
        self.sched_on.setChecked(bool(sch.get("enabled")))
        self.start_at.setTime(QTime.fromString(sch.get("start_at") or "01:00", "HH:mm"))
        self.end_on.setChecked(bool(sch.get("end_at")))
        self.end_at.setTime(QTime.fromString(sch.get("end_at") or "07:00", "HH:mm"))
        self.grace.setValue(int(sch.get("grace_minutes", 3)))
        self.logged_off.setChecked(bool(sch.get("run_when_logged_off")))
        self._update_desc()
        for (sec, key), w in self.widgets.items():
            v = s[sec].get(key)
            if isinstance(w, QSpinBox):
                w.setValue(int(v or 0))
            elif isinstance(w, QDoubleSpinBox):
                w.setValue(float(v or 0))
            elif isinstance(w, QCheckBox):
                w.setChecked(bool(v))
            elif isinstance(w, QComboBox):
                i = w.findData(v)
                w.setCurrentIndex(max(0, i))
            elif isinstance(w, QTimeEdit):
                w.setTime(QTime.fromString(v or "00:00", "HH:mm"))
            elif isinstance(w, QPlainTextEdit):
                w.setPlainText("\n".join(v or []))
        for name, (e, _st) in self.tool_edits.items():
            e.setText(s["tools"].get(name, ""))
        self._show_tools(s["tools"])
        self.refresh_task_status()
        self.reload_tip_button()

    def _show_tools(self, tools_cfg, after=None):
        """Check each tool in the background (it runs them to read their versions) and show the result."""
        for _n, (_e, st) in self.tool_edits.items():
            st.setText("Checking...")

        def done(rep):
            ok = theme.current["status"]["ok"]
            bad = theme.current["status"]["corrupt"]
            for name, (_e, st) in self.tool_edits.items():
                r = rep[name]
                lines = []
                if r["custom_problem"]:
                    lines.append(f"<span style='color:{bad}'>Your location doesn't work: {r['custom_problem']}.</span>")
                if r["path"]:
                    where = "your location" if r["source"] == "custom" else "found automatically"
                    lines.append(f"<span style='color:{ok}'>\u2713</span> Using {r['path']} ({where})"
                                 + (f"<br>{r['version']}" if r["version"] else ""))
                else:
                    lines.append(f"<span style='color:{bad}'>\u2717 Not found: required.</span> Install it, or "
                                 "enter where it is.")
                st.setTextFormat(Qt.RichText)
                st.setText("<br>".join(lines))
            if after:
                after(rep)

        run_job(self, proc.tool_report, tools_cfg, on_done=done,
                on_fail=lambda e: [st.setText(f"Check failed: {e}") for _n, (_e2, st) in self.tool_edits.items()])

    def recheck_tools(self):
        """Save the locations as entered and check every tool again (clears the dashboard error)."""
        s = settings_mod.load()
        for name, (e, _st) in self.tool_edits.items():
            s["tools"][name] = e.text().strip()
        settings_mod.save(s)
        from .. import advisor
        advisor.refresh_task_status()

        def report(rep):
            self.changed.emit()
            missing = [n for n, r in rep.items() if not r["path"]]
            broken = [n for n, r in rep.items() if r["custom_problem"]]
            if not missing and not broken:
                info(self, "Tools", "All tools found and working.")
            else:
                msg = []
                if missing:
                    msg.append("Not found: " + ", ".join(missing) + ".")
                if broken:
                    msg.append("These locations don't work: " + ", ".join(broken) + " (see the notes under each).")
                info(self, "Tools", " ".join(msg) + " Fix the location, or install the tool, then press Recheck again.")

        self._show_tools(s["tools"], after=report)

    def _update_desc(self):
        from .. import active_hours
        self.end_at.setEnabled(self.end_on.isChecked())
        end = self.end_at.time().toString("HH:mm") if self.end_on.isChecked() else ""
        self.hours_desc.setText(active_hours.describe(self.start_at.time().toString("HH:mm"), end))

    def _restore_tips(self):
        s = settings_mod.load()
        n = len(s["ui"].get("dismissed_tips") or [])
        s["ui"]["dismissed_tips"] = []
        settings_mod.save(s)
        self.restore_tips.setEnabled(False)
        self.changed.emit()
        info(self, "Tips", f"{n} dismissed tip(s) will show again where they still apply." if n else
             "No tips were dismissed.")

    def reload_tip_button(self):
        self.restore_tips.setEnabled(bool(settings_mod.load()["ui"].get("dismissed_tips")))

    def refresh_task_status(self):
        if os.environ.get("FRAMEMEDIC_DEMO") == "1":       # screenshots: not this PC's real task
            self._show_task({"installed": True, "state": "Ready", "next_run": "at the start time", "last_run": "-",
                             "last_result": "0"})
            return
        run_job(self, scheduler.status, on_done=self._show_task)

    def _show_task(self, st):
        if not st.get("installed"):
            self.task_status.setText("Not installed.")
        else:
            self.task_status.setText(f"Installed ({st.get('state')}). Next run {st.get('next_run') or '-'}, "
                                     f"last run {st.get('last_run') or '-'} (result {st.get('last_result')}).")

    def collect(self) -> dict:
        s = settings_mod.load()
        s["mode"] = "replace" if self.r_replace.isChecked() else "report"
        for (sec, key), w in self.widgets.items():
            if isinstance(w, QSpinBox):
                s[sec][key] = w.value()
            elif isinstance(w, QDoubleSpinBox):
                s[sec][key] = round(w.value(), 2)
            elif isinstance(w, QCheckBox):
                s[sec][key] = w.isChecked()
            elif isinstance(w, QComboBox):
                s[sec][key] = w.currentData()
            elif isinstance(w, QTimeEdit):
                s[sec][key] = w.time().toString("HH:mm")
            elif isinstance(w, QPlainTextEdit):
                s[sec][key] = [ln.strip() for ln in w.toPlainText().splitlines() if ln.strip()]
        for name, (e, _st) in self.tool_edits.items():
            s["tools"][name] = e.text().strip()
        s["schedule"].update(enabled=self.sched_on.isChecked(), start_at=self.start_at.time().toString("HH:mm"),
                             end_at=self.end_at.time().toString("HH:mm") if self.end_on.isChecked() else "",
                             grace_minutes=self.grace.value(), run_when_logged_off=self.logged_off.isChecked())
        return s

    def save(self):
        old = settings_mod.load()
        s = self.collect()
        if s["thresholds"]["deep_errors_suspect"] > s["thresholds"]["deep_errors_corrupt"]:
            error(self, "Settings", "The suspect threshold must not be above the corrupt threshold.")
            return
        if s["mode"] == "replace" and old["mode"] != "replace":
            if not confirm(self, "Turn on auto-replace",
                           f"From the next run, up to {s['replace']['max_per_run']} corrupt files per run will be moved "
                           "to a quarantine folder and Sonarr/Radarr will be told to delete their record and download "
                           "a new copy. Quarantined files are deleted after "
                           f"{s['replace']['quarantine_days']} days once a good replacement has passed its check.\n\n"
                           "Turn on auto-replace?", "Turn on"):
                return
        settings_mod.save(s)
        sched_changed = any(s["schedule"].get(k) != old["schedule"].get(k)
                            for k in ("enabled", "start_at", "end_at", "grace_minutes", "run_when_logged_off"))
        sch = s["schedule"]
        # also when nothing changed but the task is missing or starts another copy of FrameMedic
        if sched_changed or (sch["enabled"] and scheduler.needs_repair(sch, scheduler.status())):
            if sch["enabled"]:
                ok, msg = scheduler.install_from_settings(sch)
                if not ok:
                    error(self, "Scheduled task", f"Couldn't create the scheduled task:\n{msg}")
            else:
                st = scheduler.status()
                if st.get("installed"):
                    scheduler.remove()
        from .. import advisor
        advisor.refresh_task_status()
        self.reload()
        self.changed.emit()
        info(self, "Settings", "Saved.")

    def reset(self):
        if not confirm(self, "Restore defaults", "Reset checks, tolerances, replacement, performance and drive "
                                                 "settings to their defaults? Connections, the mode and active "
                                                 "hours are kept.", "Reset"):
            return
        s = settings_mod.load()
        d = settings_mod.DEFAULTS
        for sec in ("checks", "thresholds", "replace", "recheck", "smart"):
            s[sec] = dict(d[sec])
        for k in ("workers", "priority", "pause_while_plex_transcoding"):
            s["schedule"][k] = d["schedule"][k]
        settings_mod.save(s)
        self.reload()
        self.changed.emit()

from __future__ import annotations

import os

from PySide6.QtCore import QTime, Signal, Qt
from PySide6.QtWidgets import (QScrollArea, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QRadioButton,
                               QSpinBox, QTimeEdit, QVBoxLayout, QWidget)

from .. import proc, scheduler, settings as settings_mod
from . import theme
from .widgets import confirm, error, info, page_header, page_scroll
from .worker import run_job

# (section, key, kind, label, help, extra)
SPEC = {
    "Checks": [
        ("checks", "deep_segments", "int", "Samples per file", "Short segments decoded across each file (plus one near the end).", (1, 60)),
        ("checks", "deep_segments_new", "int", "Samples per new file", "Recently added files get a closer look.", (1, 120)),
        ("checks", "segment_seconds", "int", "Seconds per sample", "", (2, 60)),
        ("checks", "new_file_days", "int", "A file counts as new for (days)", "New files are checked first.", (0, 365)),
        ("checks", "min_file_age_minutes", "int", "Skip files changed in the last (minutes)", "They may still be importing.", (0, 1440)),
        ("checks", "hwaccel", "combo", "GPU decoding", "Much less CPU. Falls back to the CPU automatically.",
         [("d3d11va", "On (Direct3D 11)"), ("dxva2", "On (DXVA2, older GPUs)"), ("", "Off (CPU only)")]),
        ("checks", "hwaccel_min_height", "int", "Use the GPU from this video height", "Smaller video is faster on the CPU.", (0, 4320)),
        ("checks", "decode_threads", "int", "CPU threads per check", "", (1, 16)),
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
        ("replace", "max_per_run", "int", "Files replaced per run", "", (0, 1000)),
        ("replace", "abort_if_new_corrupt_over", "int", "Safety brake: stop if a run finds more than", "new corrupt files (usually a drive problem). Replacements pause until you release it.", (1, 100000)),
        ("replace", "min_age_hours", "int", "Don't replace files changed in the last (hours)", "", (0, 720)),
        ("replace", "max_strikes", "int", "Give up after this many bad copies", "The bad release is blocklisted after the first repeat.", (1, 10)),
        ("replace", "replacement_timeout_hours", "int", "Flag if no replacement arrives within (hours)", "", (1, 2000)),
        ("replace", "quarantine_days", "int", "Keep quarantined files for (days)", "After a good replacement passed its own check.", (0, 3650)),
    ],
    "Silent corruption (checksums)": [
        ("fingerprint", "enabled", "bool", "Keep checksums of every file that passed its checks",
         "A SHA-256 fingerprint, taken once and re-verified later. Reads each file in full, gradually, at low priority.", None),
        ("fingerprint", "verify_days", "int", "Re-verify checksums every (days)", "0 = never re-verify.", (0, 3650)),
        ("fingerprint", "changed_verdict", "combo", "A changed checksum on an unmodified file is",
         "Silent corruption (bitrot): the content changed although nothing modified the file.",
         [("suspect", "Suspect (report only)"), ("corrupt", "Corrupt (replace automatically)")]),
    ],
    "Content checks": [
        ("content", "detect_black", "bool", "Flag files whose picture is black in most samples", "", None),
        ("content", "detect_frozen", "bool", "Flag files whose picture is frozen in most samples", "", None),
        ("content", "detect_silence", "bool", "Flag files whose audio is silent in most samples", "", None),
        ("content", "share", "float", "Share of samples that must be affected", "One black or quiet sample is normal (fades, credits).", (0.2, 1.0)),
        ("runtime", "enabled", "bool", "Compare each file's length with the runtime Sonarr/Radarr expect", "", None),
        ("runtime", "suspect_below", "float", "Suspect when shorter than this share of the runtime", "", (0.05, 1.0)),
        ("runtime", "corrupt_below", "float", "Corrupt when shorter than this share of the runtime", "Samples, trailers and cut-off copies.", (0.0, 1.0)),
        ("checks", "zero_blocks_sampled", "int", "Blocks read to spot zero-filled data (quick check)", "Unwritten data from incomplete downloads or copies. 0 = off.", (0, 256)),
    ],
    "Junk & leftovers": [
        ("junk", "enabled", "bool", "List programs, shortcuts, partial downloads and leftover archives found in library folders",
         "Nothing is deleted or moved automatically.", None),
    ],
    "Updates": [
        ("updates", "check_on_start", "bool", "Check for new versions when the app starts",
         "At most once a day, from the project's GitHub releases. Nothing is installed without asking.", None),
    ],
    "Re-checking": [
        ("recheck", "suspect_days", "int", "Re-check suspect files every (days)", "0 = never.", (0, 3650)),
        ("recheck", "ok_days", "int", "Re-check OK files every (days)", "New random sample points each time. 0 = never.", (0, 3650)),
    ],
    "Performance": [
        ("schedule", "workers", "int", "Files checked at once", "2 is gentle on spinning disks.", (1, 16)),
        ("schedule", "priority", "combo", "Priority", "", [("below_normal", "Below normal (recommended)"), ("idle", "Idle (slowest)")]),
        ("schedule", "pause_while_plex_transcoding", "bool", "Pause while Plex is transcoding", "Needs the Plex connection.", None),
    ],
    "Drive health": [
        ("smart", "enabled", "bool", "Check drive health at the start of each run", "", None),
        ("smart", "pause_replacements_if_failing", "bool", "Pause replacements if a disk reports failing", "", None),
    ],
}


class SettingsPage(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.widgets: dict[tuple[str, str], QWidget] = {}
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(24, 20, 24, 24)
        lay.setSpacing(4)
        lay.addWidget(page_header("Settings", "Changes apply from the next run. Hover a field for more detail."))

        g = QGroupBox("Mode")
        gl = QVBoxLayout(g)
        self.r_report = QRadioButton("Report only: find and list problems, change nothing")
        self.r_replace = QRadioButton("Auto-replace: quarantine corrupt files and have Sonarr/Radarr download new copies")
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.r_report)
        self.mode_group.addButton(self.r_replace)
        gl.addWidget(self.r_report)
        gl.addWidget(self.r_replace)
        lay.addWidget(g)

        g = QGroupBox("FrameMedic active hours")
        form = QFormLayout(g)
        form.setHorizontalSpacing(18)
        self.sched_on = QCheckBox("Run automatically every day (Windows Task Scheduler)")
        form.addRow("", self.sched_on)
        self.start_at = QTimeEdit()
        self.start_at.setDisplayFormat("HH:mm")
        self.start_at.setMaximumWidth(100)
        form.addRow("Start at", self.start_at)
        row = QHBoxLayout()
        self.end_on = QCheckBox("Stop at")
        self.end_at = QTimeEdit()
        self.end_at.setDisplayFormat("HH:mm")
        self.end_at.setMaximumWidth(100)
        row.addWidget(self.end_on)
        row.addWidget(self.end_at)
        row.addStretch(1)
        form.addRow("End time (optional)", row)
        self.hours_desc = QLabel("")
        self.hours_desc.setObjectName("muted")
        self.hours_desc.setWordWrap(True)
        form.addRow("", self.hours_desc)
        self.grace = QSpinBox()
        self.grace.setRange(0, 60)
        self.grace.setMaximumWidth(140)
        form.addRow("Let checks in progress finish for (minutes)", self.grace)
        self.logged_off = QCheckBox("Also run when nobody is logged in")
        self.logged_off.setToolTip("Needs the app to be started as administrator once, when you save.")
        form.addRow("", self.logged_off)
        self.task_status = QLabel("")
        self.task_status.setObjectName("muted")
        self.task_status.setWordWrap(True)
        form.addRow("Task", self.task_status)
        for w in (self.start_at, self.end_at):
            w.timeChanged.connect(self._update_desc)
        self.end_on.toggled.connect(self._update_desc)
        lay.addWidget(g)

        for title, fields in SPEC.items():
            g = QGroupBox(title)
            form = QFormLayout(g)
            form.setHorizontalSpacing(18)
            for sec, key, kind, label, help_, extra in fields:
                w = self._make(kind, extra)
                w.setToolTip(help_)
                self.widgets[(sec, key)] = w
                lbl = QLabel(label)
                lbl.setToolTip(help_)
                if help_ and kind != "bool":
                    box = QWidget()
                    bl = QVBoxLayout(box)
                    bl.setContentsMargins(0, 0, 0, 0)
                    bl.setSpacing(1)
                    bl.addWidget(w)
                    h = QLabel(help_)
                    h.setObjectName("muted")
                    h.setWordWrap(True)
                    bl.addWidget(h)
                    form.addRow(lbl, box)
                elif kind == "bool":
                    w.setText(label)
                    if help_:
                        box = QWidget()
                        bl = QVBoxLayout(box)
                        bl.setContentsMargins(0, 0, 0, 0)
                        bl.setSpacing(1)
                        bl.addWidget(w)
                        h = QLabel(help_)
                        h.setObjectName("muted")
                        h.setWordWrap(True)
                        h.setContentsMargins(22, 0, 0, 0)
                        bl.addWidget(h)
                        form.addRow("", box)
                    else:
                        form.addRow("", w)
                else:
                    form.addRow(lbl, w)
            lay.addWidget(g)

        g = QGroupBox("Tools")
        self.tools_group = g
        form = QFormLayout(g)
        note = QLabel("FrameMedic needs FFmpeg (ffmpeg + ffprobe) and smartmontools (smartctl). Neither is "
                      "included. Get them from <a href='https://ffmpeg.org/download.html'>ffmpeg.org</a> "
                      "(or 'winget install Gyan.FFmpeg') and "
                      "<a href='https://www.smartmontools.org/wiki/Download'>smartmontools.org</a> "
                      "(or 'winget install smartmontools.smartmontools').<br><br>"
                      "They're found automatically on PATH and in the usual install folders. If yours are "
                      "somewhere else, enter the program or the folder it's in (e.g. C:\\ffmpeg or "
                      "C:\\ffmpeg\\bin), then press <b>Recheck</b>. Leave a box empty to find it automatically.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        note.setTextFormat(Qt.RichText)
        note.setOpenExternalLinks(True)
        form.addRow(note)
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
            box = QWidget()
            bl = QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            r = QHBoxLayout()
            r.addWidget(e, 1)
            r.addWidget(b)
            r.addWidget(fb)
            bl.addLayout(r)
            bl.addWidget(st)
            form.addRow(name, box)
            self.tool_edits[name] = (e, st)
        rc = QPushButton("Recheck")
        rc.setObjectName("primary")
        rc.setToolTip("Save these locations and check that each tool runs")
        rc.clicked.connect(self.recheck_tools)
        rrow = QHBoxLayout()
        rrow.addWidget(rc)
        rrow.addStretch(1)
        form.addRow("", rrow)
        lay.addWidget(g)

        row = QHBoxLayout()
        save = QPushButton("Save settings")
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        reset = QPushButton("Restore defaults")
        reset.clicked.connect(self.reset)
        row.addStretch(1)
        row.addWidget(reset)
        row.addWidget(save)
        lay.addSpacing(10)
        lay.addLayout(row)
        lay.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(page_scroll(inner))

    @staticmethod
    def _make(kind, extra):
        if kind == "int":
            w = QSpinBox()
            w.setRange(*extra)
            w.setMaximumWidth(140)
        elif kind == "float":
            w = QDoubleSpinBox()
            w.setRange(*extra)
            w.setSingleStep(0.05)
            w.setDecimals(2)
            w.setMaximumWidth(140)
        elif kind == "bool":
            w = QCheckBox()
        elif kind == "combo":
            w = QComboBox()
            for val, text in extra:
                w.addItem(text, val)
            w.setMaximumWidth(260)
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
        """Scroll to the Tools section (from the dashboard's missing-tool error)."""
        sa = self.findChild(QScrollArea)
        if sa:
            sa.ensureWidgetVisible(self.tools_group, 0, 40)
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
        self.hours_desc.setText(
            active_hours.describe(self.start_at.time().toString("HH:mm"), end) + "\n\n"
            "When the end time is reached, checks in progress get a few minutes to finish (or are left for next "
            "time), a replacement in progress is always completed or undone, and the rest continues at the next "
            "start. Windows can cross midnight, e.g. 22:00 to 06:00. If the PC restarts during active hours, the "
            "run picks up again when you log in.")

    def refresh_task_status(self):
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

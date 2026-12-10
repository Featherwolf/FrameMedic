from __future__ import annotations

from PySide6.QtCore import QTime, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QRadioButton,
                               QSpinBox, QTimeEdit, QVBoxLayout, QWidget)

from .. import proc, scheduler, settings as settings_mod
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
    "Re-checking": [
        ("recheck", "suspect_days", "int", "Re-check suspect files every (days)", "0 = never.", (0, 3650)),
        ("recheck", "ok_days", "int", "Re-check OK files every (days)", "New random sample points each time. 0 = never.", (0, 3650)),
    ],
    "Schedule": [
        ("schedule", "enabled", "bool", "Run automatically every night", "Uses Windows Task Scheduler.", None),
        ("schedule", "start_at", "time", "Start at", "", None),
        ("schedule", "stop_at", "time", "Stop starting new checks at", "", None),
        ("schedule", "max_runtime_minutes", "int", "Maximum run time (minutes)", "", (5, 1440)),
        ("schedule", "workers", "int", "Files checked at once", "2 is gentle on spinning disks.", (1, 16)),
        ("schedule", "priority", "combo", "Priority", "", [("below_normal", "Below normal (recommended)"), ("idle", "Idle (slowest)")]),
        ("schedule", "pause_while_plex_transcoding", "bool", "Pause while Plex is transcoding", "Needs the Plex connection.", None),
        ("schedule", "run_when_logged_off", "bool", "Also run when nobody is logged in", "Needs the app to be started as administrator when you save.", None),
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
                    w.setText(label + (f"  ({help_})" if help_ else ""))
                    form.addRow("", w)
                else:
                    form.addRow(lbl, w)
            if title == "Schedule":
                row = QHBoxLayout()
                self.task_status = QLabel("")
                self.task_status.setObjectName("muted")
                self.task_status.setWordWrap(True)
                row.addWidget(self.task_status, 1)
                form.addRow("Task", row)
            lay.addWidget(g)

        g = QGroupBox("Tools")
        form = QFormLayout(g)
        note = QLabel("FFmpeg is required and not included. Install it with 'winget install Gyan.FFmpeg' or from "
                      "ffmpeg.org. smartmontools is optional (smartmontools.org). Leave a path empty to find it "
                      "automatically.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        form.addRow(note)
        self.tool_edits = {}
        for name in ("ffmpeg", "ffprobe", "smartctl"):
            e = QLineEdit()
            b = QPushButton("Browse")
            b.clicked.connect(lambda _=False, n=name, ed=e: self._browse(n, ed))
            st = QLabel("")
            st.setObjectName("muted")
            st.setWordWrap(True)
            box = QWidget()
            bl = QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            r = QHBoxLayout()
            r.addWidget(e, 1)
            r.addWidget(b)
            bl.addLayout(r)
            bl.addWidget(st)
            form.addRow(name, box)
            self.tool_edits[name] = (e, st)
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
        p, _ = QFileDialog.getOpenFileName(self, f"Find {name}", "", f"{name}.exe (*.exe)")
        if p:
            edit.setText(p)

    def reload(self):
        s = settings_mod.load()
        (self.r_replace if s["mode"] == "replace" else self.r_report).setChecked(True)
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
        found = proc.find_tools(s["tools"])
        for name, (e, st) in self.tool_edits.items():
            e.setText(s["tools"].get(name, ""))
            st.setText(f"Using: {found[name]}" if found[name] else ("Not found" + (" (optional)" if name == "smartctl" else
                                                                                  " - required")))
        self.refresh_task_status()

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
                            for k in ("enabled", "start_at", "max_runtime_minutes", "run_when_logged_off"))
        if sched_changed:
            if s["schedule"]["enabled"]:
                hours = max(1, s["schedule"]["max_runtime_minutes"] / 60 + 1)
                ok, msg = scheduler.install(s["schedule"]["start_at"], hours, s["schedule"]["run_when_logged_off"])
                if not ok:
                    error(self, "Scheduled task", f"Couldn't create the scheduled task:\n{msg}")
            else:
                st = scheduler.status()
                if st.get("installed"):
                    scheduler.remove()
        self.reload()
        self.changed.emit()
        info(self, "Settings", "Saved.")

    def reset(self):
        if not confirm(self, "Restore defaults", "Reset checks, tolerances, replacement, schedule and drive settings "
                                                 "to their defaults? Connections and the mode are kept.", "Reset"):
            return
        s = settings_mod.load()
        d = settings_mod.DEFAULTS
        for sec in ("checks", "thresholds", "replace", "recheck", "schedule", "smart"):
            s[sec] = dict(d[sec])
        settings_mod.save(s)
        self.reload()
        self.changed.emit()

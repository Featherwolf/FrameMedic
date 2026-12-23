from __future__ import annotations

import os

from PySide6.QtCore import QTime, Signal, Qt
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                               QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QPushButton, QRadioButton, QSpinBox, QTabWidget, QTimeEdit, QVBoxLayout,
                               QWidget)

from .. import proc, scheduler, settings as settings_mod
from . import theme
from .widgets import FormCard, confirm, error, info, page_header, page_scroll
from .worker import run_job

# (section, key, kind, label, help, extra)
PRIORITIES = [("below_normal", "Below normal (recommended)"), ("idle", "Idle (slowest)")]
CONTENT = [
        ("content", "detect_black", "bool", "Flag a black picture", "When the picture is black in most samples.", None),
        ("content", "detect_frozen", "bool", "Flag a frozen picture", "When the picture doesn't change in most samples.", None),
        ("content", "detect_silence", "bool", "Flag silent audio", "When the audio is silent in most samples.", None),
        ("content", "share", "float", "Share of samples that must be affected", "One black or quiet sample is normal (fades, credits).", (0.2, 1.0)),
        ("runtime", "enabled", "bool", "Compare length with the expected runtime", "Catches samples, trailers and cut-off copies.", None),
        ("runtime", "suspect_below", "float", "Suspect below this share of the runtime", "0.50 = shorter than half the expected runtime.", (0.05, 1.0)),
        ("runtime", "corrupt_below", "float", "Corrupt below this share of the runtime", "0.25 = shorter than a quarter of the expected runtime.", (0.0, 1.0)),
        ("checks", "zero_blocks_sampled", "int", "Blocks read to spot zero-filled data", "Finds unwritten data from incomplete downloads. 0 = off.", (0, 256)),
]
TOLERANCES = [
        ("thresholds", "deep_errors_corrupt", "int", "Decode errors that mean corrupt", "Across all samples of a file. Clean files score 0-6.", (1, 10000)),
        ("thresholds", "deep_errors_suspect", "int", "Decode errors that mean suspect", "Suspect files are reported, never replaced automatically.", (1, 10000)),
        ("thresholds", "min_frame_ratio", "float", "Minimum share of frames per sample", "Below this, a sample counts as damaged.", (0.05, 1.0)),
        ("thresholds", "audio_errors_forgiven_per_segment", "int", "Audio errors forgiven per sample", "Audio decoders complain once or twice right after a jump.", (0, 20)),
        ("thresholds", "min_duration_seconds", "int", "Minimum duration (seconds)", "Shorter (or no duration) means corrupt.", (0, 3600)),
        ("thresholds", "require_audio", "bool", "A file without audio is corrupt", "Otherwise it's only suspect.", None),
        ("thresholds", "ignore_patterns", "lines", "Ignore these ffmpeg messages", "One per line; harmless messages that aren't counted.", None),
]
CHECKSUMS = [
        ("fingerprint", "enabled", "bool", "Keep a checksum of every file that passed its checks",
         "Detects silent corruption later. Reads each file once, at low priority.", None),
        ("fingerprint", "verify_days", "int", "Re-verify checksums every (days)",
         "Spread evenly across scans, so the whole library is never due at once. 0 = never re-verify.", (0, 3650)),
        ("fingerprint", "changed_verdict", "combo", "A changed checksum on an unmodified file is",
         "The content changed although nothing modified the file (bitrot).",
         [("suspect", "Suspect (report only)"), ("corrupt", "Corrupt (replace automatically)")]),
]
JUNK = [
        ("junk", "enabled", "bool", "Look for junk and leftovers in library folders",
         "Programs, shortcuts and partial downloads. Nothing is moved automatically.", None),
]
WINDOW = [
        ("ui", "close_to_tray", "bool", "Keep running in the notification area when the window is closed",
         "Scans keep going. Right-click the icon near the clock to open or quit.", None),
        ("ui", "theme", "combo", "Appearance", "Switches straight away.",
         [("system", "Follow Windows"), ("light", "Light"), ("dark", "Dark")]),
        ("ui", "show_tips", "bool", "Show tips in the Setup check",
         "Problems and warnings always show.", None),
]
UPDATES = [
        ("updates", "check_on_start", "bool", "Check for updates automatically",
         "At start-up and then every few hours while FrameMedic runs. Nothing installs without asking unless you "
         "turn on automatic install.", None),
        ("updates", "check_every_hours", "int", "Check every (hours)", "While FrameMedic is running. 24 by default.",
         (1, 168)),
        ("updates", "auto_install", "bool", "Install updates automatically",
         "Downloads and verifies the update, waits until no scan is running, then gives you a minute to say Not now "
         "before it restarts FrameMedic. An installation for all users still asks you (it needs admin approval).",
         None),
        ("updates", "include_betas", "bool", "Include beta versions",
         "Get test versions before their final release. They may have rough edges.", None),
]
SPEC = {
    # --- Schedule: when FrameMedic works, and how hard
    "Speed and load": [
        ("schedule", "workers", "int", "Files checked at once", "2 is gentle on spinning disks.", (1, 16)),
        ("schedule", "priority", "combo", "Priority", "Windows priority of the checks, so the PC stays responsive.", PRIORITIES),
        ("checks", "hwaccel", "device", "Decode video on", "A GPU uses much less CPU. Falls back to the CPU "
         "automatically if it can't decode a file.", None),
        ("checks", "hwaccel_min_height", "int", "Use the GPU from this video height", "Smaller video is faster on the CPU.", (0, 4320)),
        ("checks", "decode_threads", "int", "CPU threads per check", "Only used when a file is decoded on the CPU.", (1, 16)),
        ("schedule", "pause_while_plex_transcoding", "bool", "Pause while a media server is transcoding", "Deep checks and checksums, for Plex, Jellyfin or Emby when "
         "connected.", None),
    ],
    "Re-checking": [
        ("recheck", "suspect_days", "int", "Re-check suspect files every (days)", "0 = never.", (0, 3650)),
        ("recheck", "ok_days", "int", "Re-check OK files every (days)",
         "New random sample points each time, spread evenly across scans. 0 = never.", (0, 3650)),
    ],
    # --- Checks: what is looked at
    "What's checked": [
        ("checks", "deep_segments", "int", "Samples per file", "Short segments decoded across each file, plus one near the end.", (1, 60)),
        ("checks", "deep_segments_new", "int", "Samples per new file", "Recently added files get a closer look.", (1, 120)),
        ("checks", "segment_seconds", "int", "Seconds per sample", "How long each decoded sample is.", (2, 60)),
        ("checks", "new_file_days", "int", "A file counts as new for (days)", "New files are checked first.", (0, 365)),
        ("checks", "min_file_age_minutes", "int", "Skip files changed in the last (minutes)", "They may still be importing.", (0, 1440)),
        ("checks", "follow_renames", "bool", "Keep results when a file is renamed or moved",
         "A file deep-checked from 0.4.0 on and renamed or moved on its drive (the same file: its ID, size, time "
         "and fingerprint, never its name) isn't checked again as new. A copy counts as new.", None),
        ("checks", "recheck_moved", "bool", "Check files again when they're moved to another folder",
         "For moves by you, Sonarr/Radarr or another program, with the file itself unchanged: an OK file is "
         "checked again in its normal place in the scan order. Off: it keeps its results. Either way, a file whose content changed is always "
         "checked again, and one that changes without being modified (its checksum differs) is always reported.",
         None),
        ("checks", "recheck_moved_days", "int", "...unless deep-checked in the last (days)",
         "A moved file checked this recently keeps its results. 0 = always check again.", (0, 3650)),
    ],
    "Content checks": CONTENT,
    "Tolerances (advanced)": TOLERANCES,
    # --- Replacement: what happens to a broken file
    "Replacement limits": [
        ("replace", "max_per_run", "int", "Files replaced per run", "The rest wait for the next run. 0 = none.", (0, 1000)),
        ("replace", "max_per_day", "int", "Files replaced per day, at most",
         "Across all runs in any 24 hours. Limits the damage if a check ever goes wrong.", (0, 10000)),
        ("replace", "min_age_hours", "int", "Don't replace files changed in the last (hours)", "Gives a fresh download time to settle before it can be replaced.", (0, 720)),
        ("replace", "max_strikes", "int", "Give up after this many bad copies", "Each bad release is blocklisted (from the first, when that's on under Sonarr/Radarr and it's clearly the one).", (1, 10)),
        ("replace", "replacement_timeout_hours", "int", "Flag if no replacement arrives within (hours)", "The replacement is then listed under Needs attention.", (1, 2000)),
    ],
    "Safety brake": [
        ("replace", "brake_enabled", "bool", "Use the safety brake",
         "Pauses automatic replacement when a run finds unusually many problems, or many files fail the same way, "
         "until you've looked and released it. Recommended.", None),
        ("replace", "abort_if_new_corrupt_over", "int", "New corrupt files in one run", "More usually means a drive problem. Replacements pause until you release the brake.", (1, 100000)),
        ("replace", "brake_same_message_files", "int", "Files failing the same way",
         "This many files flagged only for the same kind of error message: a damaged batch, or a checking problem. "
         "Replacements pause until you've looked at a few and released the brake.", (2, 100000)),
        ("smart", "pause_replacements_if_failing", "bool", "Pause replacements while a disk reports failing",
         "A failing disk can make good files look corrupt. One that isn't connected any more counts until you choose "
         "Forget this disk on the Drives page.", None),
    ],
    "Sonarr/Radarr": [
        ("arr", "restore_monitoring", "bool", "Put monitoring back after a replacement",
         "FrameMedic monitors an episode or movie to get its new copy. If it wasn't monitored before, it's "
         "unmonitored again once the new copy passed its check (or you restore the original). Off: never.", None),
        ("arr", "blocklist_first", "bool", "Blocklist the download a broken file came from",
         "So Sonarr/Radarr fetches a different release. A first try does it only when the file is clearly what "
         "that download brought (not a pack, nor changed since); a repeat always does.", None),
        ("arr", "health_gate", "bool", "Wait while Sonarr/Radarr can't download",
         "When its own health checks report all its indexers, or a download client, unavailable, nothing is "
         "replaced until a later scan (its record would be deleted with no way to get a new copy).", None),
        ("arr", "queue_progress", "bool", "Show how replacements are downloading",
         "Reads Sonarr/Radarr's download queue while a replacement waits for its new copy: progress, time left, "
         "and when an import is blocked. Shown on Replacements and in the sidebar.", None),
        ("arr", "new_imports_minutes", "int", "Check new downloads every (minutes)",
         "While FrameMedic is open, it asks Sonarr/Radarr what they imported and checks those files once they've "
         "settled (see Skip files changed), up to 25 at a time. 0 = off.", (0, 1440)),
        ("arr", "tag_broken", "bool", "Tag items with a broken file",
         "Tags a series or movie with a broken file or a replacement under way framemedic-corrupt in "
         "Sonarr/Radarr, and removes it once that's over. Turned off, tags stay (Sonarr/Radarr's mass editor "
         "removes them).", None),
    ],
    "Report broken download": [
        ("report", "my_sites", "lines", "Your indexer and tracker sites",
         "One per line, e.g. https://indexer.example. Report broken download opens a site only if it's listed here.",
         {"height": 64, "placeholder": "https://indexer.example"}),
    ],
    # --- Integrity: the library and the drives over time
    "Silent corruption (checksums)": CHECKSUMS,
    "Drive health": [
        ("smart", "enabled", "bool", "Check drive health at the start of each scan",
         "Windows' own basic check each time. Full SMART readings need smartctl and, for most drives, administrator "
         "rights.", None),
    ],
    "Junk & leftovers": JUNK,
    # --- App: the window, updates and tools
    "Window & tips": WINDOW,
    "Updates": UPDATES,
}
# fields placed by hand inside the Quarantine section (with its folder choice), not a section of their own
EXTRA_FIELDS = [
    ("replace", "quarantine_days", "int", "Keep quarantined files for (days)", "Counted from when the new copy passed its own check.", (0, 3650)),
    ("replace", "without_arr", "combo", "Broken files in folders without Sonarr/Radarr",
     "They can't be replaced. Held files are never deleted.",
     [("report", "Report only"), ("quarantine", "Hold in quarantine")]),
    ("replace", "refresh_media_servers", "bool", "Tell Plex/Jellyfin/Emby when a file moves",
     "After a file goes to quarantine or back, they rescan just its folder.", None),
]
TABS = [
    ("Schedule", ["Speed and load", "Re-checking"]),
    ("Checks", ["What's checked", "Content checks", "Tolerances (advanced)"]),
    ("Replacement", ["Replacement limits", "Safety brake", "Sonarr/Radarr", "Report broken download"]),
    ("Integrity", ["Silent corruption (checksums)", "Drive health", "Junk & leftovers"]),
    ("App", ["Window & tips", "Updates"]),
]
LABEL_W = 280
FIELD_W = 110          # number fields all the same width          # one label column for every section, so fields line up


class Section(FormCard):
    """A settings card: title inside, labels in one aligned column, explanations behind (i) hints."""

    def __init__(self, title: str):
        super().__init__(title, label_width=LABEL_W)


class SettingsPage(QWidget):
    changed = Signal()
    theme_changed = Signal()
    setup_requested = Signal()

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
        self.tabs.tabBar().setDrawBase(False)       # the theme draws one full-width line instead
        lay.addWidget(self.tabs, 1)
        pages = {}
        for name, _ in TABS:
            inner_tab = QWidget()
            tl = QVBoxLayout(inner_tab)
            tl.setContentsMargins(0, 12, 8, 12)
            tl.setSpacing(10)
            pages[name] = tl
            self.tabs.addTab(page_scroll(inner_tab), name)

        # --- Replacement starts with the mode; Schedule with the active hours
        self.sections = {}
        g = Section("Mode")
        self.sections["Mode"] = g
        self.r_report = QRadioButton("Report only")
        self.r_replace = QRadioButton("Auto-replace")
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.r_report)
        self.mode_group.addButton(self.r_replace)
        g.add_choices("When a file is corrupt", [
            (self.r_report, "Find and list problems; change nothing."),
            (self.r_replace, "Quarantine corrupt files and have Sonarr/Radarr download new copies.")])
        pages["Replacement"].addWidget(g)

        g = Section("FrameMedic active hours")
        self.sections["FrameMedic active hours"] = g
        self.sched_on = QCheckBox()
        g.add_check("Run automatically every day", self.sched_on,
                    "Uses a Windows scheduled task. A run cut short by a restart resumes at log-in.")
        self.start_at = QTimeEdit()
        self.start_at.setDisplayFormat("HH:mm")
        self.start_at.setFixedWidth(FIELD_W)
        g.add("Start at", self.start_at)
        self.end_on = QCheckBox()
        g.add_check("Stop at a set time", self.end_on,
                    "Unfinished work pauses and continues at the next start. Can cross midnight.")
        self.end_at = QTimeEdit()
        self.end_at.setDisplayFormat("HH:mm")
        self.end_at.setFixedWidth(FIELD_W)
        g.add("Stop at", self.end_at)
        self.hours_desc = QLabel("")
        self.hours_desc.setObjectName("muted")
        self.hours_desc.setWordWrap(True)
        g.add("", self.hours_desc, expand=True)
        self.grace = QSpinBox()
        self.grace.setRange(0, 60)
        self.grace.setFixedWidth(FIELD_W)
        g.add("Let checks in progress finish for (minutes)", self.grace,
              "Checks still running at the end time get this long to finish.")
        self.logged_off = QCheckBox()
        g.add_check("Also run when nobody is logged in", self.logged_off,
                    "Needs the app to be started as administrator once, when you save.")
        self.task_status = QLabel("")
        self.task_status.setObjectName("muted")
        self.task_status.setWordWrap(True)
        g.add("Scheduled task", self.task_status, expand=True)
        for w in (self.start_at, self.end_at):
            w.timeChanged.connect(self._update_desc)
        self.end_on.toggled.connect(self._update_desc)
        pages["Schedule"].addWidget(g)

        # --- the sections from SPEC, on their tabs
        tab_of = {sec: tab for tab, secs in TABS for sec in secs}
        self.sections = getattr(self, "sections", {})
        for title, fields in SPEC.items():
            g = Section(title)
            self.sections[title] = g
            for sec, key, kind, label, help_, extra in fields:
                w = self._make(kind, extra)
                self.widgets[(sec, key)] = w
                if kind == "bool":
                    g.add_check(label, w, help_)
                else:
                    g.add(label, w, help_, expand=(kind == "lines"), top=(kind == "lines"))
            pages[tab_of[title]].addWidget(g)

        pages["Checks"].insertWidget(1, self._order_section())
        brake = self.widgets[("replace", "brake_enabled")]
        for key in ("abort_if_new_corrupt_over", "brake_same_message_files"):
            brake.toggled.connect(self.widgets[("replace", key)].setEnabled)
        self.widgets[("ui", "theme")].currentIndexChanged.connect(self._theme_picked)
        self.restore_tips = QPushButton("Show dismissed tips again")
        self.restore_tips.clicked.connect(self._restore_tips)
        self.sections["Window & tips"].add("", self.restore_tips)
        wiz = QPushButton("Run the first-time setup again")
        wiz.clicked.connect(self.setup_requested.emit)
        self.sections["Window & tips"].add("", wiz)

        # --- where quarantined files go
        g = Section("Quarantine")
        self.sections["Quarantine"] = g
        self.q_drive = QRadioButton("A folder at the top of each library's drive")
        self.q_folder = QRadioButton("One folder I choose")
        self.q_group = QButtonGroup(self)
        self.q_group.addButton(self.q_drive)
        self.q_group.addButton(self.q_folder)
        g.add_choices("Where quarantined files go", [
            (self.q_drive, "Named FrameMedic-quarantine. Moving a file there is instant."),
            (self.q_folder, "Files from other drives are copied, checked, and only then removed from the library.")])
        self.q_path = QLineEdit()
        self.q_browse = QPushButton("Browse...")
        self.q_browse.clicked.connect(self._pick_quarantine)
        qrow = QHBoxLayout()
        qrow.setSpacing(8)
        qrow.addWidget(self.q_path, 1)
        qrow.addWidget(self.q_browse)
        g.add("Folder", qrow, expand=True)
        self.q_folder.toggled.connect(self._q_mode)
        for sec, key, kind, label, help_, extra in EXTRA_FIELDS:
            w = self._make(kind, extra)
            self.widgets[(sec, key)] = w
            g.add(label, w, help_)
        pages["Replacement"].insertWidget(3, g)          # Mode, limits, brake, then quarantine

        # --- Tools
        g = Section("Tools")
        self.tools_group = g
        note = QLabel("Required: <a href='https://ffmpeg.org/download.html'>FFmpeg</a>. For full drive health "
                      "readings: <a href='https://www.smartmontools.org/wiki/Download'>smartmontools</a>. "
                      "Leave a box empty to find it automatically.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        note.setTextFormat(Qt.RichText)
        note.setOpenExternalLinks(True)
        g.add("", note, "Or with winget: Gyan.FFmpeg and smartmontools.smartmontools. Enter the program or "
                        "its folder if it isn't found.", expand=True)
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
        rc = self.recheck_btn = QPushButton("Recheck")
        rc.setObjectName("primary")
        rc.setToolTip("Save these locations and check that each tool runs")
        rc.clicked.connect(self.recheck_tools)
        g.add("", rc)
        pages["App"].addWidget(g)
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
        elif kind == "device":
            from .. import gpu
            w = QComboBox()
            for val, text in gpu.choices():
                w.addItem(text, val)
            w.setMinimumWidth(260)
        elif kind == "time":
            w = QTimeEdit()
            w.setDisplayFormat("HH:mm")
            w.setMaximumWidth(100)
        else:
            w = QPlainTextEdit()
            opts = extra if isinstance(extra, dict) else {}
            if opts.get("height"):
                w.setFixedHeight(opts["height"])
            else:
                w.setMinimumHeight(120)
            if opts.get("placeholder"):
                w.setPlaceholderText(opts["placeholder"])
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

    def focus_section(self, title: str) -> bool:
        """Open the tab a section is on and scroll to it, from a notice whose cause is set there (e.g. "Safety
        brake", "FrameMedic active hours"). False if there's no such section."""
        g = self.sections.get(title)
        if g is None:
            return False
        for i in range(self.tabs.count()):
            sa = self.tabs.widget(i)
            if sa is not None and sa.isAncestorOf(g):
                self.tabs.setCurrentIndex(i)
                if hasattr(sa, "ensureWidgetVisible"):
                    sa.ensureWidgetVisible(g)
                return True
        return False

    def focus_tools(self):
        """Open the Tools tab (from the dashboard's missing-tool error)."""
        self.tabs.setCurrentIndex([n for n, _ in TABS].index("App"))
        sa = self.tabs.currentWidget()
        if hasattr(sa, "ensureWidgetVisible"):
            sa.ensureWidgetVisible(self.tools_group)
        self.tool_edits["ffmpeg"][0].setFocus()

    def _order_section(self) -> QWidget:
        """Deep-check order: the warning signs as a list you drag (or move with the buttons); top goes first."""
        g = Section("Deep-check order")
        lw = QListWidget()
        lw.setObjectName("deepOrder")
        lw.setDragDropMode(QAbstractItemView.InternalMove)
        lw.setDefaultDropAction(Qt.MoveAction)
        lw.setSelectionMode(QAbstractItemView.SingleSelection)
        lw.setFixedWidth(400)
        lw.setSpacing(1)
        lw.model().rowsMoved.connect(lambda *_: self._number_order())
        self.widgets[("checks", "deep_order")] = lw
        up, down, reset = QPushButton("Move up"), QPushButton("Move down"), QPushButton("Reset to default")

        def move(step):
            r = lw.currentRow()
            if r < 0 or not 0 <= r + step < lw.count():
                return
            it = lw.takeItem(r)
            lw.insertItem(r + step, it)
            lw.setCurrentRow(r + step)
            self._number_order()

        up.clicked.connect(lambda: move(-1))
        down.clicked.connect(lambda: move(1))
        reset.clicked.connect(lambda: self._fill_order(None))
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(lw)
        row = QHBoxLayout()
        for b in (up, down, reset):
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        g.add("Check files with these signs first", box,
              "Top first; drag to reorder. Files you asked to re-check and new or changed files always go first. "
              "Files with none of these signs come last, newest first.", top=True)
        return g

    ORDER_LABELS = {"plex": "Your media server couldn't read it", "probe_suspect": "The quick check found something odd",
                    "runtime": "Shorter than its expected runtime", "corrupt_neighbour": "Another file in its folder is corrupt",
                    "low_bitrate": "Much lower bitrate than its folder", "probe_warnings": "Its structure has warnings",
                    "corrupt_in_show": "The same show has corrupt files"}

    def _number_order(self):
        lw = self.widgets[("checks", "deep_order")]
        for i in range(lw.count()):
            it = lw.item(i)
            it.setText(f"{i + 1}.  {self.ORDER_LABELS.get(it.data(Qt.UserRole), it.data(Qt.UserRole))}")

    def _fill_order(self, order):
        from ..engine import deep_order
        lw = self.widgets[("checks", "deep_order")]
        lw.clear()
        for k in deep_order(order):
            it = QListWidgetItem()
            it.setData(Qt.UserRole, k)
            lw.addItem(it)
        self._number_order()
        h = sum(lw.sizeHintForRow(i) + 2 * lw.spacing() for i in range(lw.count()))
        lw.setFixedHeight(h + 2 * lw.frameWidth() + 4)

    def reload(self):
        self._loading = True
        try:
            self._reload()
        finally:
            self._loading = False

    def _reload(self):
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
            if isinstance(w, QListWidget):
                self._fill_order(v)
                continue
            if (sec, key) == ("checks", "hwaccel"):          # method and adapter in one choice
                v = f"{v or ''}|{s['checks'].get('hwaccel_device') or ''}" if v else "|"
                if w.findData(v) < 0:                         # a GPU that isn't in this PC (any more)
                    w.addItem(f"GPU: {s['checks'].get('hwaccel_device')} (not found)", v)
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
        (self.q_folder if s["replace"].get("quarantine_location") == "folder" else self.q_drive).setChecked(True)
        self.q_path.setText(s["replace"].get("quarantine_folder") or "")
        self._q_mode()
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
                    need = ("required" if name in ("ffmpeg", "ffprobe") else
                            "needed for full drive health readings (Windows' basic disk health works without it)")
                    lines.append(f"<span style='color:{bad}'>\u2717 Not found: {need}.</span> Install it, or "
                                 "enter where it is.")
                st.setTextFormat(Qt.RichText)
                st.setText("<br>".join(lines))
            if after:
                after(rep)

        run_job(self, proc.tool_report, tools_cfg, key="tools", busy=self.recheck_btn, on_done=done,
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

    def _theme_picked(self, _i=None):
        """Appearance is a display choice, not a scan setting: it's saved and applied at once."""
        if getattr(self, "_loading", False):
            return
        s = settings_mod.load()
        new = self.widgets[("ui", "theme")].currentData()
        if s["ui"].get("theme", "system") != new:
            s["ui"]["theme"] = new
            settings_mod.save(s)
            self.theme_changed.emit()

    def _q_mode(self, *_):
        on = self.q_folder.isChecked()
        self.q_path.setEnabled(on)
        self.q_browse.setEnabled(on)

    def _pick_quarantine(self):
        d = QFileDialog.getExistingDirectory(self, "Quarantine folder")
        if d:
            self.q_path.setText(os.path.normpath(d))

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
        run_job(self, scheduler.status, key="task", on_done=self._show_task)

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
            if isinstance(w, QListWidget):
                s[sec][key] = [w.item(i).data(Qt.UserRole) for i in range(w.count())]
            elif isinstance(w, QSpinBox):
                s[sec][key] = w.value()
            elif isinstance(w, QDoubleSpinBox):
                s[sec][key] = round(w.value(), 2)
            elif isinstance(w, QCheckBox):
                s[sec][key] = w.isChecked()
            elif (sec, key) == ("checks", "hwaccel"):
                method, _, dev = (w.currentData() or "|").partition("|")
                s["checks"]["hwaccel"], s["checks"]["hwaccel_device"] = method, dev
            elif isinstance(w, QComboBox):
                s[sec][key] = w.currentData()
            elif isinstance(w, QTimeEdit):
                s[sec][key] = w.time().toString("HH:mm")
            elif isinstance(w, QPlainTextEdit):
                s[sec][key] = [ln.strip() for ln in w.toPlainText().splitlines() if ln.strip()]
        for name, (e, _st) in self.tool_edits.items():
            s["tools"][name] = e.text().strip()
        s["replace"]["quarantine_location"] = "folder" if self.q_folder.isChecked() else "drive"
        s["replace"]["quarantine_folder"] = os.path.normpath(self.q_path.text().strip()) if self.q_path.text().strip() else ""
        s["schedule"].update(enabled=self.sched_on.isChecked(), start_at=self.start_at.time().toString("HH:mm"),
                             end_at=self.end_at.time().toString("HH:mm") if self.end_on.isChecked() else "",
                             grace_minutes=self.grace.value(), run_when_logged_off=self.logged_off.isChecked())
        return s

    def save(self):
        old = settings_mod.load()
        s = self.collect()
        if s["thresholds"]["deep_errors_suspect"] > s["thresholds"]["deep_errors_corrupt"]:
            error(self, "Settings", "'Decode errors that mean suspect' can't be more than 'Decode errors that mean "
                                    "corrupt' (Settings > Checks > Tolerances (advanced)). Nothing was saved.")
            return
        if s["replace"]["quarantine_location"] == "folder":
            why = settings_mod.quarantine_folder_problem(s, s["replace"]["quarantine_folder"])
            if why:
                self.tabs.setCurrentIndex([n for n, _ in TABS].index("Replacement"))
                error(self, "Quarantine folder", why)
                return
        if not s["replace"].get("brake_enabled", True) and old["replace"].get("brake_enabled", True):
            if not confirm(self, "Turn off the safety brake",
                           "Without the safety brake, automatic replacement carries on even when a run finds "
                           "unusually many problems or many files fail the same way (often a drive or checking "
                           "problem, not damage).\n\nStill in place: the per-run and per-day limits, a fresh check "
                           "before any file moves, quarantine before anything is deleted, and the pause while a "
                           "drive reports failing. A brake that's on now stays on until you release it.\n\n"
                           "Turn off the safety brake?", "Turn off"):
                return
        if s["arr"].get("tag_broken") and not old["arr"].get("tag_broken"):
            if not confirm(self, "Tag items in Sonarr/Radarr",
                           "After each scan, FrameMedic will add the tag framemedic-corrupt to every series or movie "
                           "with a broken file or a replacement under way, and remove it from the others, so you can "
                           "filter by it in Sonarr/Radarr. Turning this off later leaves the tags; remove them with "
                           "Sonarr/Radarr's mass editor.\n\n"
                           "Tag items in Sonarr/Radarr?", "Turn on"):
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

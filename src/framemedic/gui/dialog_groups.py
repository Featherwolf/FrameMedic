"""Release groups behind broken files, and avoiding one in Sonarr/Radarr (only after you confirm what changes)."""
from __future__ import annotations

from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QLabel, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

import logging

from .. import engine
from ..clients import AVOID_SCORE, ApiError
from .widgets import choose, plain_tip
from .worker import run_job

log = logging.getLogger("framemedic")


class ReleaseGroupsDialog(QDialog):

    def __init__(self, con, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("Release groups behind broken files")
        self.resize(680, 440)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 12)
        note = QLabel("The release groups of broken files FrameMedic replaced, most first (replaced by "
                      "0.4.0 on). Avoid one to have Sonarr/Radarr stop grabbing its releases: you'll see exactly "
                      "what changes first.")
        note.setWordWrap(True)
        note.setObjectName("muted")
        lay.addWidget(note)
        self.groups = engine.release_groups(con)
        self.t = QTableWidget(len(self.groups), 2)
        self.t.setHorizontalHeaderLabels(["Release group", "Broken files"])
        self.t.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.t.setSelectionMode(QAbstractItemView.SingleSelection)
        self.t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.t.verticalHeader().setVisible(False)
        self.t.horizontalHeader().setStretchLastSection(True)
        for i, g in enumerate(self.groups):
            for j, v in enumerate([g["group"], str(g["count"])]):
                it = QTableWidgetItem(v)
                it.setToolTip(plain_tip(v))
                self.t.setItem(i, j, it)
        self.t.setColumnWidth(0, 220)
        self.t.itemSelectionChanged.connect(self._selected)
        lay.addWidget(self.t, 1)
        if not self.groups:
            empty = QLabel("None yet: a group is listed once a broken file of theirs has been replaced.")
            empty.setObjectName("muted")
            lay.addWidget(empty)
        row = QHBoxLayout()
        self.avoid_btn = QPushButton("Avoid in Sonarr/Radarr...")
        self.avoid_btn.setToolTip("Shows what it would change in Sonarr/Radarr, and changes it only if you say so")
        self.avoid_btn.setEnabled(False)
        self.avoid_btn.clicked.connect(self.avoid)
        row.addWidget(self.avoid_btn)
        row.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        lay.addLayout(row)

    def reject(self):
        """Close, except while changes are being made: their result is always shown (and closing a dialog whose
        job is still running would take FrameMedic down with it)."""
        if "groups-apply" in getattr(self, "_job_keys", set()):
            return
        super().reject()

    def _say(self, text: str):
        choose(self, "Avoid a release group", text, [], plain=True)       # (shown as plain text, never markup)

    def _group(self) -> dict | None:
        rows = {i.row() for i in self.t.selectedItems()}
        return self.groups[rows.pop()] if len(rows) == 1 else None

    def _selected(self):
        self.avoid_btn.setEnabled(self._group() is not None)

    def _arrs(self, g) -> list:
        return [a for cid, a in self.ctx.arrs.items() if cid in g["services"] and hasattr(a, "avoid_group")]

    def avoid(self):
        g = self._group()
        if g is None:
            return
        arrs = self._arrs(g)
        if not arrs:
            self._say("None of the Sonarr/Radarr connections these files came from can be used now.")
            return

        def read():
            out = []
            for a in arrs:
                try:
                    out.append((a, a.avoid_group(g["group"])))
                except ApiError as e:
                    out.append((a, str(e)))
            return out
        run_job(self, read, key="groups-read", busy=(self.avoid_btn,), on_done=lambda r: self._ask(g, r),
                on_fail=lambda e: self._say("Sonarr/Radarr couldn't be asked."))

    def _ask(self, g, plans):
        lines, todo = [], []
        for a, p in plans:
            if isinstance(p, str):
                lines.append(f"{a.name}: can't: {p}.")
                continue
            change = [(pid, name) for pid, name, score in p["profiles"] if score > AVOID_SCORE]
            if not change and not p["new"]:
                lines.append(f"{a.name}: already avoided.")
                continue
            lines.append(f"{a.name}:")
            if p["new"]:
                lines.append(f"  - add the custom format \"{p['format']}\" (release group matches {p['pattern']})")
            for _, name in change:
                lines.append(f"  - in the quality profile \"{name}\", score it {AVOID_SCORE}")
            todo.append((a, [pid for pid, _ in change]))
        if not todo:
            self._say("\n".join(lines))
            return
        text = (f"To have Sonarr/Radarr stop grabbing releases from {g['group']}, FrameMedic would make these "
                "changes:\n\n" + "\n".join(lines) + "\n\nFiles you already have from that group then count as "
                "below your profile's cutoff, so where upgrades are allowed Sonarr/Radarr may fetch better ones. "
                "To undo it, delete that custom format in Sonarr/Radarr (Settings > Custom Formats).")
        if choose(self, "Avoid a release group", text, ["Make these changes"], plain=True) != 0:
            return

        def apply():
            done = []
            for a, ids in todo:
                try:
                    r = a.avoid_group(g["group"], ids)
                except ApiError as e:
                    r = {"added": False, "changed": 0, "error": str(e)}
                what = (("custom format added, " if r["added"] else "") +
                        f"{r['changed']} quality profile(s) changed")
                log.info("%s: avoid release group %s: %s%s", a.name, g["group"], what,
                         f"; stopped: {r['error']}" if r["error"] else "")
                if not r["error"]:
                    done.append(f"{a.name}: done ({what}).")
                elif r["added"] or r["changed"]:
                    done.append(f"{a.name}: partly done ({what}), then: {r['error']}. Check it in Sonarr/Radarr "
                                "(Settings > Custom Formats and Profiles).")
                else:
                    done.append(f"{a.name}: not done: {r['error']}.")
            return done
        run_job(self, apply, key="groups-apply", busy=(self.avoid_btn,),
                on_done=lambda r: self._say("\n".join(r)),
                on_fail=lambda e: self._say("Sonarr/Radarr couldn't be asked; check there what changed."))

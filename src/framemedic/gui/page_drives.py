"""The Drives page: each drive with what was found on it, the worst first, and what to do about it."""
from __future__ import annotations

import html
import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .. import drives, proc, settings as settings_mod, smart
from ..util import fmt_ts
from . import theme
from .widgets import Card, banner, confirm, error, info, page_header, page_scroll, plain_tip, swatch
from .worker import run_job

COLUMNS = ["Status", "Drive", "Used by", "SMART last read", "What was found"]
AS_ADMIN = ("quit FrameMedic (right-click its icon near the clock), start it again with Run as administrator, "
            "and choose Check now")
READ_TIPS = {"-": "A pool or virtual disk has no SMART data of its own. Its drives are listed separately.",
             "Never": "SMART readings need smartctl and, for most drives, administrator rights.",
             "Can't be read": "An administrator's check couldn't read it. Some USB enclosures and RAID controllers don't "
                              "pass SMART on."}


def libraries_on(r: dict, roots) -> list[str]:
    """The library folders on a drive, by its letters (the folders themselves aren't looked at)."""
    on = {str(c).upper() + ":" for c in r["state"].get("letters") or []}
    return [p for p in roots if os.path.splitdrive(p)[0].upper() in on]


class DrivesPage(QWidget):
    changed = Signal()                           # something was checked, forgotten or seen

    def __init__(self, get_con, parent=None):
        super().__init__(parent)
        self.get_con = get_con
        self.rows: list[dict] = []
        self.lines: list[dict | None] = []       # the drives in the order shown; None is the pools' heading
        self.roots: list[str] = []
        self.chosen: dict | None = None          # the drive whose details are shown, kept when the list changes
        self.shown = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        inner = QWidget()
        outer.addWidget(page_scroll(inner))
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(24, 20, 24, 16)
        lay.setSpacing(10)
        header = page_header("Drive health", " ")
        self.sub = header.findChildren(QLabel)[1]
        lay.addWidget(header)
        self.paused = banner("", "err")
        self.note = banner("", "info")
        lay.addWidget(self.paused)
        lay.addWidget(self.note)
        c = Card("Drives")
        self.t = QTableWidget(0, len(COLUMNS))
        self.t.setHorizontalHeaderLabels(COLUMNS)
        self.t.setSelectionMode(QAbstractItemView.SingleSelection)
        self.t.setSizeAdjustPolicy(QAbstractItemView.AdjustToContents)       # every drive shows; the page scrolls
        self.t.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        from .tables import setup_table
        self.t_cw = setup_table(self.t, "drives_2")          # ("drives" were the columns before 0.4.2)
        self.t.itemSelectionChanged.connect(self._picked)
        c.add(self.t)
        row = QHBoxLayout()
        self.btn = QPushButton("Check now")
        self.btn.setObjectName("primary")
        self.btn.clicked.connect(self.check_now)
        self.when = QLabel("")
        self.when.setObjectName("muted")
        self.when.setWordWrap(True)
        row.addWidget(self.btn)
        row.addWidget(self.when, 1)
        c.lay.addLayout(row)
        lay.addWidget(c)
        self.card = Card()
        self.name = QLabel("")
        self.name.setObjectName("cardTitle")
        self.name.setTextFormat(Qt.PlainText)
        self.text = QLabel("")
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.RichText)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.card.add(self.name)
        self.card.add(self.text)
        row = QHBoxLayout()
        self.seen_btn = QPushButton("I've seen this")
        self.seen_btn.setToolTip("Hide this warning until it gets worse")
        self.seen_btn.clicked.connect(self.seen)
        self.forget_btn = QPushButton("Forget this disk")
        self.forget_btn.setObjectName("danger")
        self.forget_btn.clicked.connect(self.forget)
        row.addWidget(self.seen_btn)
        row.addWidget(self.forget_btn)
        row.addStretch(1)
        self.card.lay.addLayout(row)
        self.card.hide()
        lay.addWidget(self.card)
        lay.addStretch(1)

    # ---- the list
    def reload(self):
        s = settings_mod.load()
        self.smartctl = bool(proc.find_tools(s["tools"]).get("smartctl"))
        self.rows = smart.latest(self.get_con())
        self.roots = list(settings_mod.library_roots(s))
        self.checks = bool(s["smart"].get("enabled"))
        self.pauses = bool(self.checks and s["smart"].get("pause_replacements_if_failing"))
        shown = ([(r["id"], r["at"], r["kind"], r["status"], r["detail"]) for r in self.rows], self.roots,
                 self.smartctl, self.checks, self.pauses, theme.current["surface"])
        if shown == self.shown:                  # (looked at again during a scan: leave the list alone)
            return
        self.shown = shown
        self._banners()
        pools = [r for r in self.rows if r["state"].get("virtual")]
        self.lines = [r for r in self.rows if r not in pools] + ([None] + pools if pools else [])
        self.t.blockSignals(True)
        self.t.setRowCount(0)
        self.t.clearSpans()
        self.t_cw.fit_soon()
        for i, r in enumerate(self.lines):
            self.t.insertRow(i)
            if r is None:
                it = QTableWidgetItem("Pools and virtual disks")
                it.setFlags(Qt.NoItemFlags)
                self.t.setItem(i, 0, it)
                self.t.setSpan(i, 0, 1, len(COLUMNS))
                continue
            for j, (v, tip) in enumerate(self._cells(r)):
                it = QTableWidgetItem(v)
                it.setToolTip(plain_tip(tip).replace("\n", "<br>"))
                if j == 0:
                    it.setIcon(swatch(theme.current["status"][drives.look(r)[1]]))
                self.t.setItem(i, j, it)
        self.t.setVisible(bool(self.rows))
        self.when.setText(self._when())
        if self.rows:
            self.t.selectRow(self._still())
        self.t.blockSignals(False)
        self._picked()

    def _cells(self, r: dict) -> list[tuple[str, str]]:
        """What's in each column for a drive, and its tooltip."""
        libs = libraries_on(r, self.roots)
        letters, n = ", ".join(f"{c}:" for c in r["state"].get("letters") or []), len(libs)
        used = " \u00b7 ".join(x for x in (letters, f"{n} library folder{'s' if n != 1 else ''}" if n else "") if x)
        said, read, found = drives.look(r)[0], drives.smart_read(r), drives.summary(r)
        return [(said, said),
                (drives.label(r), drives.title(r) + (f"\nSerial {r['serial']}" if r["serial"] else "")),
                (used, "\n".join([letters] + libs) if used else "No drive letter"),
                (read, READ_TIPS.get(read, "")), (found, found)]

    def _still(self) -> int:
        """Where the chosen drive is now in the list; the first one when it isn't there."""
        was = self.chosen or {}
        for same in (("serial", "disk"), ("serial",)):
            for i, r in enumerate(self.lines):
                if r and was.get(same[-1]) and all(r[k] == was[k] for k in same):
                    return i
        return 0 if self.lines[0] else 1

    def _when(self) -> str:
        if not self.rows:
            return "Not checked yet."
        at = self.rows[0]["at"]
        real = [r for r in self.rows if not r["state"].get("virtual") and not r["state"].get("missing")]
        n = sum(r["state"].get("smart_at") == at for r in real)
        return f"Last checked {fmt_ts(at)}." + (f" SMART was read from {n} of {len(real)} drives." if real else "")

    def _banners(self):
        self.sub.setText("Checked when you choose Check now." if not self.checks else "Checked at the start of each scan."
                         + (" A failing drive pauses replacements and deletions." if self.pauses else ""))
        bad = [r for r in self.rows if r["status"] == "failing"]
        lines = [f"{drives.title(r)} {'was failing and is gone' if r['kind'] == 'missing' else 'is failing'}. "
                 f"{drives.what_ends_it(r, self.smartctl)}" for r in bad]
        if bad:
            lines.insert(0, "Replacements and deletions are paused." if self.pauses else
                         "Replacements carry on: pausing them for a failing drive is switched off in Settings.")
        self.paused.setText("\n".join(lines))
        self.paused.setVisible(bool(bad))
        n, notes = sum(map(drives.needs_admin, self.rows)), []
        if not self.checks:
            notes.append("Drive checks at the start of each scan are switched off in Settings.")
        if not self.smartctl:
            notes.append("smartctl wasn't found, so only Windows' basic check is used. Install smartmontools (free, "
                         "from smartmontools.org), or choose smartctl.exe in Settings > App > Tools.")
        elif n and not proc.is_admin():
            notes.append(f"{n} drive{'s have' if n != 1 else ' has'} no SMART reading from the last 30 days. For a full "
                         f"check, {AS_ADMIN}. Once a month is enough.")
        self.note.setText("\n".join(notes))
        self.note.setVisible(bool(notes))

    # ---- the drive that's picked
    def _picked(self):
        i = self.t.currentRow()
        r = self.lines[i] if 0 <= i < len(self.lines) else None
        if r is None and self.lines:             # (the pools' heading)
            return
        self.chosen = r
        self.card.setVisible(r is not None)
        if r is None:
            return
        s = r["state"]
        self.name.setText(drives.title(r))
        self.text.setText(self._details(r, libraries_on(r, self.roots)))
        self.seen_btn.setVisible(smart.can_see(r))
        self.forget_btn.setText("Forget this disk" if s.get("missing") else "Forget this finding")
        self.forget_btn.setVisible(smart.can_forget(r))

    def _details(self, r: dict, libs: list[str]) -> str:
        e, s, st = html.escape, r["state"], theme.current["status"]
        said, colour = drives.look(r)
        first = f"<span style='color:{st[colour]}'>\u25cf</span> <b>{e(said)}</b>"
        if r["kind"] == "missing":
            first += f" since {fmt_ts(s['missing'], with_time=False)}"
        elif r["kind"] == "basic":
            first += ". Windows reports no problems, but it can miss a failing drive. SMART tells more."
        elif r["kind"] == "unknown":
            first += f". {e(drives.summary(r))}."
        out = [first]
        for what, do, level in drives.findings(r):
            dot = {"failing": st["corrupt"], "warning": st["suspect"]}.get(level, st["pending"])
            out.append(f"<span style='color:{dot}'>\u25cf</span> {e(what[:1].upper() + what[1:])}. {e(do)}")
        clears = drives.what_clears_it(r, self.smartctl)
        if clears:
            out.append(f"<b>{e(clears)}</b>")
        facts = [f"Serial {r['serial']}" if r["serial"] else "", drives.size_words(s.get("size")),
                 f"{s['temp']} C" if s.get("temp") else "",
                 f"on for {s['hours']:,} hours ({s['hours'] / 8766:.1f} years)" if s.get("hours") else "",
                 f"{s['used']}% of its rated life used" if s.get("used") is not None else ""]
        quiet = [" \u00b7 ".join(x for x in facts if x), f"Library folders: {', '.join(libs)}" if libs else ""]
        out += [f"<span style='color:{theme.current['ink2']}'>{e(x)}</span>" for x in quiet if x]
        return "<br>".join(out)

    def seen(self):
        self._change(smart.seen, self.chosen)

    def forget(self):
        r = self.chosen
        if r is None:
            return
        what = drives.to_forget(r)
        if r["state"].get("missing"):
            text = (f"Forget {drives.title(r)}?\n\n" + (f"What was found on it stops counting: {what}.\n\n" if what
                                                        else "")
                    + "If you connect it again, what was found counts again until it's read as fine.")
        else:
            text = (f"Forget what was found on {drives.title(r)}?\n\n{what}.\n\nThis can't be read again, so "
                    "FrameMedic can't tell whether it's still so. Only do this if you know the drive is fine.")
        if r["status"] == "failing" and self.pauses:
            text += "\n\nReplacements and deletions start again once no drive is failing."
        do = "Forget this disk" if r["state"].get("missing") else "Forget this finding"
        if confirm(self, do, text, do, plain=True):
            self._change(smart.forget, r)

    def _change(self, change, r: dict | None):
        if r is None:
            return
        try:
            done = change(self.get_con(), r)
        except Exception as e:                   # noqa: BLE001 - (the database is busy, say)
            error(self, "Drive health", f"Nothing was changed: {e}")
            return
        self.reload()
        self.changed.emit()
        if not done:
            info(self, "Drive health", "The drives were checked again meanwhile, so nothing was changed. The list is "
                                       "up to date now.")

    def check_now(self):
        self.btn.setEnabled(False)
        self.btn.setText("Checking...")
        tools = proc.find_tools(settings_mod.load()["tools"])

        def work():
            from .. import store
            con = store.connect()
            try:
                return smart.check_and_record(con, tools["smartctl"])     # the same check as each run
            finally:
                con.close()

        def ended(said: str = ""):
            self.btn.setEnabled(True)
            self.btn.setText("Check now")
            self.reload()
            self.changed.emit()
            if said:
                self.when.setText(self.when.text() + " " + said)

        def done(result):
            found, saved = result
            ended("" if found and saved else "The new check couldn't be saved; see the activity log." if found else
                  "The new check couldn't read any drive.")

        run_job(self, work, key="smart", on_done=done, on_fail=lambda e: ended(f"The new check failed: {e}"))

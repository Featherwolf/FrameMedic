"""The Dashboard's view of the run going on right now (started here, by the nightly task, or from a command
line): what it is, which stage it's at, how far along the current step and the whole run are, the files being
checked this moment and what it has found so far, with Stop / Stop now.

Everything shown is worked out by describe() from the run's live file (see live.py), so it's the same for a
run in this window and one in another process."""
from __future__ import annotations

import datetime as dt
import html
import os
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy

from ..live import STAGE_LABELS
from .widgets import Card

STALE_AFTER = 120          # seconds without news from the run before the panel says so

KIND = {"full": "Full scan", "quick": "Quick checks only", "deep": "Deep checks only", "checksums": "Checksums only",
        "new": "New downloads", "newfiles": "New files only"}
WHO = {"task": "Scheduled scan", "window": "Manual scan", "command": "Manual scan",   # by who started it
       "auto": "Automatic check"}


def fmt_dur(secs: float) -> str:
    secs = max(0, int(secs))
    if secs < 60:
        return f"{secs} s"
    m = secs // 60
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h} h {m:02d} min"
    d, h = divmod(h, 24)
    return f"{d} days {h} h"


def _clock(ts: float) -> str:
    t = dt.datetime.fromtimestamp(ts)
    today = dt.date.today()
    if t.date() == today:
        return f"{t:%H:%M}"
    if t.date() == today + dt.timedelta(days=1):
        return f"{t:%H:%M} tomorrow"
    if t.date() == today - dt.timedelta(days=1):
        return f"{t:%H:%M} yesterday"
    return f"{t:%a %H:%M}"


def _num(v) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _rate(step: dict, now: float) -> float | None:
    """Files a second in this step so far; None until there's enough to go on."""
    done, since = _num(step.get("done")), step.get("since")
    if not isinstance(since, (int, float)):
        return None
    took = now - since
    if done < 3 or took < 20:
        return None
    return done / took


def _rate_text(r: float) -> str:
    return f"{r:.1f} files a second" if r >= 1 else f"{r * 60:.1f} files a minute"


def _pct(done: int, total: int) -> str:
    frac = min(done, total) / total
    return f"{100 * frac:.1f}" if 0 < frac < 0.1 else f"{100 * frac:.0f}"


def _n(count: int, one: str, many: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else (many or one + 's')}"


def title_of(snap: dict | None) -> str:
    """What the run is called: "Scheduled scan" (the scheduled task) or "Manual scan" (from the window or a
    command line)."""
    return WHO.get((snap or {}).get("by"), "Scan")


def who_of(snap: dict | None) -> str:
    """For "Stop the scheduled scan": the run in another process, by who started it ("the scan" when that isn't
    known: no details, e.g. a scan started by another version)."""
    return {"task": "the scheduled scan", "window": "the manual scan", "command": "the manual scan"}.get(
        (snap or {}).get("by"), "the scan")


def short_text(snap: dict | None, compact: bool = False, stopping: bool = False) -> str:
    """One line for the notification-area icon, e.g. "Deep check 213/35,620"; compact (the sidebar):
    "Deep check 0.6%"."""
    if not snap:
        return "Scan in progress"
    if snap.get("stopping") or stopping:
        return "Stopping"
    step = snap.get("step") or {}
    label = str(step.get("label") or "Working")
    done, total = _num(step.get("done")), _num(step.get("total"))
    if not total:
        return label
    return f"{label} {_pct(done, total)}%" if compact else f"{label} {done:,}/{total:,}"


STOP_REASONS = {"hours": "Active hours have ended", "time": "The time limit is reached"}


def _stopping_text(snap: dict | None, stop_state: int, active: list) -> str:
    if stop_state >= 2 or (snap or {}).get("stop_now"):
        text = "Stopping now: abandoning the checks in progress (those files are checked next time)"
    elif active:
        text = (f"Stopping after the {len(active):,} check{'s' if len(active) != 1 else ''} in progress "
                "(progress is saved)")
    else:
        text = "Stopping: finishing up (progress is saved)"
    why = STOP_REASONS.get((snap or {}).get("stop_reason"))
    return f"{why}. {text}" if why else text


def describe(snap: dict | None, now: float | None = None, stop_state: int = 0, mine: bool = False) -> dict:
    """Texts and values for the panel. snap: the live file of the run that's going (None: no details yet, or a
    run that holds the lock but writes none, e.g. one started by another version). stop_state: 0 not asked to
    stop, 1 stopping after the checks in progress, 2 abandoning them. mine: the run is this window's scan."""
    now = time.time() if now is None else now
    if not snap:
        return {"title": WHO["window"] if mine else "Scan in progress",
                "sub": "Starting..." if mine else "Details aren't available for this scan (it may have been "
                                                  "started by another version of FrameMedic).",
                "right": "", "stages": [], "step_text": "Starting" if mine else "Working", "step_frac": None,
                "overall_text": "", "overall_frac": None,
                "activity": _stopping_text(None, stop_state, []) if stop_state else "",
                "activity_tip": "", "counts": "", "stale": False}
    kind = snap.get("kind")
    what = (f"Sample of {_num(snap.get('sample')):,} files" if kind == "sample" else KIND.get(kind, "Run"))
    mode = "checks only" if kind == "new" else ("Auto-replace" if snap.get("mode") == "replace" else "Report only")
    started = snap.get("started") if isinstance(snap.get("started"), (int, float)) else now
    sub = f"{what}  ·  {mode}  ·  started {_clock(started)}"
    until = snap.get("until") if isinstance(snap.get("until"), (int, float)) else None
    if until and snap.get("until_kind") == "hours":
        end = f"stops at {_clock(until)} (end of active hours)"
    elif until:
        end = f"stops at {_clock(until)} (time limit)"
    else:
        end = "runs until it's finished"
    right = f"Running {fmt_dur(now - started)}  ·  {end}"

    stages = [s for s in (snap.get("stages") or []) if s in STAGE_LABELS]
    cur = snap.get("stage") if snap.get("stage") in stages else (stages[0] if stages else "")
    i = stages.index(cur) if cur else 0
    part = str(snap.get("substage") or "")

    def stage_name(s):
        return STAGE_LABELS[s] + (f": {part}" if s == cur and part else "")
    strip = [(stage_name(s), "done" if j < i else "now" if j == i else "todo") for j, s in enumerate(stages)]

    step = snap.get("step") or {}
    label = str(step.get("label") or "Working")
    done, total = _num(step.get("done")), _num(step.get("total"))
    detail = str(step.get("detail") or "")
    stopping = bool(snap.get("stopping") or stop_state)
    rate = None if stopping or (until and now >= until) else _rate(step, now)
    if total:
        done = min(done, total)
        frac = done / total
        bits = [f"{label}: {done:,} of {total:,} ({_pct(done, total)}%)"]
        if rate:
            bits.append(_rate_text(rate))
            left = (total - done) / rate
            if until and now + left > until:
                more = int(max(0, until - now) * rate)
                bits.append(f"about {more:,} more before it stops")
            elif total > done:
                bits.append(f"about {fmt_dur(left)} left")
        step_text, step_frac = "  ·  ".join(bits), frac
    else:
        step_text, step_frac = detail or label, None          # e.g. "Listing library files (12,345)"

    n = max(1, len(stages))
    stage_txt = f"Stage {i + 1} of {n}" + (f" ({stage_name(cur)})" if cur else "")
    if until and until > started:
        used = min(max(0.0, now - started), until - started)
        overall_frac = used / (until - started)
        overall_text = (f"{stage_txt}  ·  {fmt_dur(used)} of {fmt_dur(until - started)}"
                        + (" of active hours" if snap.get("until_kind") == "hours" else " allowed"))
    else:
        overall_frac = min(1.0, (i + (step_frac or 0.0)) / n)
        overall_text = f"{stage_txt}  ·  no end time"

    active = [a for a in (snap.get("active") or []) if isinstance(a, dict) and isinstance(a.get("path"), str)]
    tip = ""
    stale = isinstance(snap.get("updated"), (int, float)) and now - snap["updated"] > STALE_AFTER
    if snap.get("stopping") or stop_state:
        activity = _stopping_text(snap, stop_state, active)
    elif snap.get("note"):
        activity = str(snap["note"])
    elif active:
        parts = []
        for a in active:
            took = now - a["since"] if isinstance(a.get("since"), (int, float)) else 0
            parts.append(f"{os.path.basename(a['path'])} ({fmt_dur(took)})")
        activity = "Now checking: " + "  ·  ".join(parts)
        tip = "\n".join(a["path"] for a in active)
    else:
        activity = detail if detail and detail != label and total else ""
    if stale:
        activity = (activity + "  ·  " if activity else "") + \
            f"no update from the scan since {_clock(snap['updated'])}"

    c = snap.get("counts") or {}
    found = [_n(_num(c.get("probed")), "quick check"), _n(_num(c.get("deep")), "deep check")]
    sums = _num(c.get("hashed")) + _num(c.get("verified"))
    if sums or "sums" in stages:
        found.append(_n(sums, "checksum"))
    found += [f"{_num(c.get('new_corrupt')):,} new corrupt", f"{_num(c.get('new_suspect')):,} new suspect"]
    if snap.get("mode") == "replace" and kind != "new":
        found.append(f"{_num(c.get('replaced')):,} replaced")
    return {"title": WHO.get(snap.get("by"), "Scan in progress"), "sub": sub, "right": right, "stages": strip,
            "step_text": step_text, "step_frac": step_frac, "overall_text": overall_text,
            "overall_frac": overall_frac, "activity": activity, "activity_tip": tip,
            "counts": ("So far: " if kind == "new" else "So far in this scan: ") + "  ·  ".join(found),
            "stale": stale}


class ElidedLabel(QLabel):
    """A one-line label that never widens the page: text that doesn't fit ends in "...", in full in its
    tooltip."""

    def __init__(self, text: str = ""):
        super().__init__()
        self.full = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(1)
        self.setText(text)

    def setText(self, text: str):  # noqa: N802 (Qt naming)
        self.full = text or ""
        self.setToolTip(self.full if self.full else "")
        self._fit()

    def resizeEvent(self, e):  # noqa: N802
        super().resizeEvent(e)
        self._fit()

    def _fit(self):
        QLabel.setText(self, self.fontMetrics().elidedText(self.full, Qt.ElideRight, max(20, self.width())))


class RunPanel(Card):
    """Hidden while nothing runs."""
    stop_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__("", "", parent)
        self.setObjectName("card")
        self.lay.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.title = QLabel("")
        self.title.setObjectName("cardTitle")
        self.sub = ElidedLabel("")
        self.sub.setObjectName("muted")
        self.right = QLabel("")
        self.right.setObjectName("muted")
        self.stop = QPushButton("Stop")
        self.stop.setObjectName("danger")
        self.stop.clicked.connect(self.stop_clicked.emit)
        head.addWidget(self.title)
        head.addWidget(self.sub, 1)
        head.addWidget(self.right)
        head.addWidget(self.stop)
        self.lay.addLayout(head)
        self.stages = QLabel("")
        self.stages.setTextFormat(Qt.RichText)
        self.stages.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.stages.setMinimumWidth(1)
        self.lay.addWidget(self.stages)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        self.step_bar, self.step_lbl = QProgressBar(), ElidedLabel("")
        self.all_bar, self.all_lbl = QProgressBar(), ElidedLabel("")
        for row, (name, bar, lbl) in enumerate((("This step", self.step_bar, self.step_lbl),
                                                 ("Overall", self.all_bar, self.all_lbl))):
            k = QLabel(name)
            k.setObjectName("muted")
            bar.setTextVisible(False)
            bar.setFixedHeight(8)
            bar.setRange(0, 1000)
            grid.addWidget(k, row, 0)
            grid.addWidget(bar, row, 1)
            grid.addWidget(lbl, row, 2)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 2)
        self.lay.addLayout(grid)
        self.activity = ElidedLabel("")
        self.counts = ElidedLabel("")
        self.counts.setObjectName("muted")
        self.lay.addWidget(self.activity)
        self.lay.addWidget(self.counts)
        self.view: dict = {}
        self.hide()

    def show_run(self, snap: dict | None, running: bool, stop_state: int = 0, now: float | None = None,
                 mine: bool = False):
        if not running:
            self.view = {}
            self.hide()
            return
        from . import theme
        t = theme.current
        v = self.view = describe(snap, now, stop_state, mine)
        self.title.setText(v["title"])
        self.sub.setText(v["sub"])
        self.right.setText(v["right"])
        self.stop.setText(("Stop", "Stop now", "Stopping...")[min(stop_state, 2)])
        self.stop.setEnabled(stop_state < 2)
        self.stop.setToolTip(("Stop after the checks in progress finish (progress is saved)",
                              "Abandon the checks in progress too; those files are checked next time",
                              "Stopping")[min(stop_state, 2)])
        parts = []
        for name, state in v["stages"]:
            if state == "done":
                parts.append(f"<span style='color:{t['ink2']}'>✓ {html.escape(name)}</span>")
            elif state == "now":
                parts.append(f"<b style='color:{t['accent']}'>● {html.escape(name)}</b>")
            else:
                parts.append(f"<span style='color:{t['ink2']}'>○ {html.escape(name)}</span>")
        self.stages.setText("&nbsp;&nbsp;›&nbsp;&nbsp;".join(parts))
        self.stages.setVisible(bool(parts))
        for bar, lbl, text, frac in ((self.step_bar, self.step_lbl, v["step_text"], v["step_frac"]),
                                     (self.all_bar, self.all_lbl, v["overall_text"], v["overall_frac"])):
            lbl.setText(text)
            if frac is None:
                bar.setRange(0, 0)          # busy, no measure yet
            else:
                bar.setRange(0, 1000)
                bar.setValue(int(1000 * frac))
        self.all_bar.setVisible(bool(v["overall_text"]))
        self.all_lbl.setVisible(bool(v["overall_text"]))
        self.activity.setText(v["activity"])
        if v["activity_tip"]:
            self.activity.setToolTip(v["activity_tip"])
        self.activity.setStyleSheet(f"color: {t['status']['suspect']};" if v["stale"] else "")
        self.activity.setVisible(bool(v["activity"]))
        self.counts.setText(v["counts"])
        self.counts.setVisible(bool(v["counts"]))
        self.show()

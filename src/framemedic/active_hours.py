"""FrameMedic active hours: a daily start time and an optional end time.

  start only            -> a run may start at `start` and continues until it has nothing left to do
  start and end         -> work is allowed from `start` until `end` (end may be after midnight,
                           e.g. 22:00-06:00); at `end` the run pauses and resumes at the next start
  end equal to start    -> treated as "no end"
"""
from __future__ import annotations

import datetime as dt


def parse(hhmm: str | None) -> dt.time | None:
    if not hhmm:
        return None
    h, m = hhmm.strip().split(":")
    return dt.time(int(h), int(m))


def normalise(start: str, end: str | None) -> tuple[dt.time, dt.time | None]:
    s, e = parse(start) or dt.time(1, 0), parse(end)
    if e is not None and e == s:
        e = None
    return s, e


def in_window(now: dt.datetime, start: str, end: str | None) -> bool:
    """Is `now` inside active hours? With no end time, any time counts (a run may continue)."""
    s, e = normalise(start, end)
    if e is None:
        return True
    t = now.time()
    if s < e:                      # same-day window, e.g. 01:00-07:00
        return s <= t < e
    return t >= s or t < e         # crosses midnight, e.g. 22:00-06:00


def window_end(now: dt.datetime, start: str, end: str | None) -> dt.datetime | None:
    """When the current window closes (None = no end). Only meaningful when in_window(now)."""
    s, e = normalise(start, end)
    if e is None:
        return None
    candidate = now.replace(hour=e.hour, minute=e.minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += dt.timedelta(days=1)
    return candidate


def next_start(now: dt.datetime, start: str) -> dt.datetime:
    """The next time active hours begin (strictly after now)."""
    s = parse(start) or dt.time(1, 0)
    candidate = now.replace(hour=s.hour, minute=s.minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += dt.timedelta(days=1)
    return candidate


def window_minutes(start: str, end: str | None) -> int | None:
    s, e = normalise(start, end)
    if e is None:
        return None
    a, b = s.hour * 60 + s.minute, e.hour * 60 + e.minute
    return (b - a) % (24 * 60)


def describe(start: str, end: str | None) -> str:
    s, e = normalise(start, end)
    if e is None:
        return f"Starts every day at {s:%H:%M} and runs until there's nothing left to check."
    mins = window_minutes(start, end)
    nxt = " the next morning" if e < s else ""
    return (f"Active every day from {s:%H:%M} to {e:%H:%M}{nxt} ({mins // 60} h {mins % 60:02d} min). "
            f"Work that isn't finished by {e:%H:%M} pauses and continues at {s:%H:%M}.")

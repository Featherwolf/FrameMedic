from __future__ import annotations

import datetime as dt
import os
import time


def key_of(path: str) -> str:
    """Canonical comparison key for a path (case-insensitive on Windows)."""
    return os.path.normcase(os.path.normpath(path)) if path else ""


def now() -> float:
    return time.time()


def fmt_ts(ts: float | None, with_time: bool = True) -> str:
    try:
        return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d") if ts else "-"
    except (OSError, OverflowError, ValueError):                 # (no time Windows can write out: damaged data)
        return "-"


def human_size(n: float | None) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def compact(n: float) -> str:
    """1,284 / 12.9K / 4.2M"""
    n = float(n)
    if abs(n) < 10_000:
        return f"{n:,.0f}"
    if abs(n) < 1_000_000:
        return f"{n / 1000:.1f}K"
    return f"{n / 1_000_000:.1f}M"


def quick_id_of(size: int, read_at) -> str:
    """quick_id, from a reader read_at(position, count) of a file of this size (an open handle)."""
    import hashlib
    h = hashlib.sha256(str(size).encode())
    if size <= 2 << 20:
        h.update(read_at(0, size))
    else:
        h.update(read_at(0, 1 << 20))
        h.update(read_at(size - (1 << 20), 1 << 20))
    return h.hexdigest()[:32]


def quick_id(path: str) -> str | None:
    """A cheap fingerprint of a file: its size plus the first and last megabyte (all of it up to 2 MB). Tells
    one file from another at the same path (two different video files essentially never match). None if
    unreadable."""
    import hashlib
    try:
        size = os.path.getsize(path)
        h = hashlib.sha256(str(size).encode())
        with open(path, "rb") as f:
            if size <= 2 << 20:
                h.update(f.read())               # small: every byte
            else:
                h.update(f.read(1 << 20))
                f.seek(-(1 << 20), 2)
                h.update(f.read(1 << 20))
        return h.hexdigest()[:32]
    except OSError:
        return None

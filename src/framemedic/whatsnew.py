"""Release notes shown inside the app, from the CHANGELOG.md bundled with it."""
from __future__ import annotations

import os
import re
import sys

from . import __version__


def changelog_text() -> str:
    """The bundled CHANGELOG.md (or the repository's, when running from source)."""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    p = os.path.join(base, "CHANGELOG.md")
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def sections(text: str | None = None) -> list[tuple[str, str]]:
    """[(version, markdown body)] newest first, from "## <version>" headings."""
    text = changelog_text() if text is None else text
    out: list[tuple[str, str]] = []
    cur, buf = None, []
    for line in text.splitlines():
        m = re.match(r"##\s+v?(\d+\.\d+\.\d+(?:-[\w.]+)?)\b", line)
        if m:
            if cur:
                out.append((cur, "\n".join(buf).strip()))
            cur, buf = m.group(1), []
        elif cur:
            buf.append(line)
    if cur:
        out.append((cur, "\n".join(buf).strip()))
    return out


def _core(v: str) -> tuple:
    from .updater import parse_version
    return parse_version(v)[:3]


def notes_since(last_seen: str | None, current: str = __version__, text: str | None = None) -> list[tuple[str, str]]:
    """The notes for this version and every version since `last_seen` (just this one after a fresh
    install). A beta shows the notes of the version it leads up to."""
    secs = sections(text)
    cur = _core(current)
    this = [s for s in secs if _core(s[0]) == cur][:1]
    if not last_seen:
        return this
    seen = _core(last_seen)
    since = [s for s in secs if seen < _core(s[0]) <= cur]
    # from one beta to the next, or from a beta to its final release: this version's notes
    return since or (this if last_seen != current else [])


def as_markdown(secs: list[tuple[str, str]]) -> str:
    return "\n\n".join(f"## {v}\n\n{body}" for v, body in secs) or "No release notes."

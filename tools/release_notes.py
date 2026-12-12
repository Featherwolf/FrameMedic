"""Print the CHANGELOG.md section for one version (used by the release workflow).

    python tools/release_notes.py v0.1.4
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def section(version: str) -> str:
    version = version.lstrip("vV")
    core = version.split("-")[0]
    with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
        text = f.read()
    m = None
    for v in (version, core):          # a beta uses the notes of the release it leads up to
        m = re.search(rf"^## {re.escape(v)}\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        if m:
            break
    body = m.group(1).strip() if m else "See CHANGELOG.md."
    if version != core:
        body = (f"**Beta of {core}, for testing.** It isn't offered as an update unless *Include beta versions* "
                "is on in Settings > App > Updates.\n\n" + body)
    return (f"{body}\n\n**Install:** download `FrameMedic-Setup.exe` below (per-user install, no admin needed). "
            "Prefer a portable app? Download `FrameMedic-Portable.exe` instead (`FrameMedic.exe` is the same file, "
            "kept so older versions can update). FrameMedic updates itself from About > "
            "Check for updates. Requires FFmpeg (smartmontools for full drive health); see the README. Verify downloads with the "
            "`.sha256` files.\n")


if __name__ == "__main__":
    # release_notes.py VERSION [--out FILE]: writing the file directly keeps characters like \u24d8 intact
    # (a Windows console or a PowerShell pipe would mangle them)
    args = sys.argv[1:]
    out = None
    if "--out" in args:
        i = args.index("--out")
        out = args[i + 1]
        del args[i:i + 2]
    text = section(args[0] if args else "")
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        print(text)

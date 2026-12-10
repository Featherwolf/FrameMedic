"""Print the CHANGELOG.md section for one version (used by the release workflow).

    python tools/release_notes.py v0.1.4
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def section(version: str) -> str:
    version = version.lstrip("vV")
    with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
        text = f.read()
    m = re.search(rf"^## {re.escape(version)}\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    body = m.group(1).strip() if m else "See CHANGELOG.md."
    return (f"{body}\n\nDownload `FrameMedic.exe` below and run it (no installer). FrameMedic also updates "
            "itself from About > Check for updates. Requires FFmpeg and smartmontools; see the README. "
            "Verify the download with `FrameMedic.exe.sha256`.\n")


if __name__ == "__main__":
    print(section(sys.argv[1] if len(sys.argv) > 1 else ""))

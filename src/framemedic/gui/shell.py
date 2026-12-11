"""Opening a file or folder in Windows (Explorer, or the file's own app). One place, so the test suite can
never open a window: under it (FRAMEMEDIC_TEST_VAULT is set) these do nothing."""
from __future__ import annotations

import os
import subprocess


def _testing() -> bool:
    return bool(os.environ.get("FRAMEMEDIC_TEST_VAULT"))


def open_path(path: str) -> None:
    """Open a folder in Explorer, or a file in its app."""
    if not _testing():
        os.startfile(path)


def show_in_folder(path: str) -> None:
    """Open Explorer at the file's folder with the file selected."""
    if not _testing():
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])

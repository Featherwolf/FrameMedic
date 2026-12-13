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


def open_url(url: str) -> None:
    """Open a web page in the browser."""
    if not _testing():
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl(url))


def _explorer() -> str:
    """Explorer from Windows' own folder (asked of Windows): never one found next to FrameMedic."""
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetWindowsDirectoryW(buf, 260)
    return os.path.join(buf.value if 0 < n < 260 else r"C:\Windows", "explorer.exe")


def show_in_folder(path: str) -> None:
    """Open Explorer at the file's folder with the file selected."""
    if not _testing():
        subprocess.Popen([_explorer(), "/select,", os.path.normpath(path)])

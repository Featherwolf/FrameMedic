"""Where the app keeps its files: %LOCALAPPDATA%\\<APP_ID> (override with FRAMEMEDIC_HOME)."""
from __future__ import annotations

import os

from . import APP_ID


def home() -> str:
    base = os.environ.get("FRAMEMEDIC_HOME") or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_ID)
    os.makedirs(base, exist_ok=True)
    return base


def sub(name: str) -> str:
    p = os.path.join(home(), name)
    os.makedirs(p, exist_ok=True)
    return p


def settings_file() -> str:
    return os.path.join(home(), "settings.json")


def db_file() -> str:
    return os.path.join(sub("state"), "library.db")


def stop_request_file() -> str:
    """Written by the app or a tray menu to ask a run in another process to stop."""
    return os.path.join(sub("state"), "STOP-REQUEST")


def brake_file() -> str:
    return os.path.join(sub("state"), "BRAKE.txt")


def log_dir() -> str:
    return sub("logs")


def report_dir() -> str:
    return sub("reports")


def tmp_dir() -> str:
    return sub("tmp")

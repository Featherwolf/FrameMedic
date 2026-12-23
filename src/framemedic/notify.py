"""Notifications after a scan, to ntfy and/or a Discord webhook (0.4.0 #15; off by default).

What's sent is counts only ("2 new broken files"), never a file, folder or show name: notifications go to a
service outside your network. The secret part of each address (the ntfy topic, the Discord webhook's id and
token) is kept in Windows Credential Manager, tied to its server's address like every other key, and never
written to settings, logs or exports."""
from __future__ import annotations

import logging
import re

from . import __version__, credstore
from .clients import ApiError, http_json

_UA = {"User-Agent": f"FrameMedic/{__version__}"}        # (Discord's front end refuses a bare Python one)

log = logging.getLogger("framemedic")

NTFY, DISCORD = "notify-ntfy", "notify-discord"
DISCORD_ORIGIN = "https://discord.com"
_DISCORD = re.compile(r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/(\d{5,25})/([A-Za-z0-9_-]{20,100})/?$")
_TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
EVENTS = {"on_corrupt": "new broken files", "on_attention": "replacements that need attention",
          "on_brake": "the safety brake", "on_drive": "a failing drive"}


def check(topic: str | None = None, hook: str | None = None) -> None:
    """Raise ValueError if either value can't be used (nothing is saved)."""
    if hook is not None and not _DISCORD.match(hook.strip()):
        raise ValueError("that isn't a Discord webhook address (https://discord.com/api/webhooks/...)")
    if topic is not None and not _TOPIC.match(topic.strip()):
        raise ValueError("a topic is letters, digits, - and _ (up to 64)")


def save_discord(webhook_url: str) -> None:
    """Keep a Discord webhook's id and token (only a real discord.com webhook address is accepted)."""
    m = _DISCORD.match((webhook_url or "").strip())
    if not m:
        raise ValueError("that isn't a Discord webhook address (https://discord.com/api/webhooks/...)")
    credstore._save(DISCORD, f"{m.group(1)}/{m.group(2)}", DISCORD_ORIGIN)


def save_ntfy(server: str, topic: str) -> None:
    """Keep an ntfy topic, tied to its server (ntfy.sh or your own)."""
    if not _TOPIC.match((topic or "").strip()):
        raise ValueError("a topic is letters, digits, - and _ (up to 64)")
    credstore._save(NTFY, topic.strip(), server)


def saved(name: str) -> bool:
    return bool(credstore._key_only(name))


def forget(name: str) -> None:
    credstore.delete_secret(credstore._v2(name))
    credstore.delete_old(name)


def run_message(stats: dict, attention: int, failing_drives: int, wanted: dict,
                gone_drives: int = 0, paused: bool = False) -> tuple[str, str] | None:
    """(title, text) for a finished scan, or None when nothing you asked to hear about happened. paused: replacements
    wait for a failing drive."""
    lines = []
    n = len(stats.get("new_corrupt") or [])
    if n and wanted.get("on_corrupt", True):
        lines.append(f"{n} new broken file{'s' if n != 1 else ''} found.")
    if stats.get("brake_set") and wanted.get("on_brake", True):
        lines.append("The safety brake stopped replacements: unusually many new broken files. Check your drives.")
    if attention and wanted.get("on_attention", True):
        lines.append(f"{attention} replacement{'s' if attention != 1 else ''} need{'' if attention != 1 else 's'} "
                     "attention.")
    if failing_drives and wanted.get("on_drive", True):
        lines.append("1 drive reports failing: back up what's on it." if failing_drives == 1 else
                     f"{failing_drives} drives report failing: back up what's on them.")
    if gone_drives and wanted.get("on_drive", True):
        lines.append(("A failing drive isn't" if gone_drives == 1 else f"{gone_drives} failing drives aren't") +
                     " connected any more" + (". Replacements stay paused: see Drives." if paused else ": see Drives."))
    if not lines:
        return None
    return "FrameMedic: " + lines[0].rstrip("."), "\n".join(lines) + "\nOpen FrameMedic for details."


def send(s: dict, title: str, text: str) -> list[str]:
    """Send to each service that's on and saved. Returns one line per service ("ntfy: sent", "Discord: ...")."""
    n = s.get("notify") or {}
    out = []
    if n.get("ntfy_on"):
        topic, state = credstore.key_for(NTFY, n.get("ntfy_server") or "")
        if not topic:
            out.append(f"ntfy: not sent ({_why(state)})")
        else:
            try:
                http_json("POST", credstore.origin_of(n["ntfy_server"]), dict(_UA),
                          {"topic": topic, "title": title, "message": text, "tags": ["film_frames"]},
                          timeout=20, op="notify")
                out.append("ntfy: sent")
            except ApiError as e:
                out.append(f"ntfy: not sent ({e})")
    if n.get("discord_on"):
        hook, state = credstore.key_for(DISCORD, DISCORD_ORIGIN)
        if not hook:
            out.append(f"Discord: not sent ({_why(state)})")
        else:
            try:
                http_json("POST", f"{DISCORD_ORIGIN}/api/webhooks/{hook}", dict(_UA),
                          {"content": f"**{title}**\n{text}", "username": "FrameMedic",
                           "allowed_mentions": {"parse": []}}, timeout=20, op="notify")
                out.append("Discord: sent")
            except ApiError as e:
                out.append(f"Discord: not sent ({e})")
    for line in out:
        log.info("notification %s", line)
    return out


def _why(state: str) -> str:
    return {"missing": "nothing saved", "moved": "its server address changed: enter it again",
            "unconfirmed": "enter it again"}.get(state, state)

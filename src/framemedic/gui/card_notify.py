"""Connections > Notifications: ntfy and Discord after a scan (counts only; off by default)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QLineEdit, QPushButton

from .. import credstore, notify, settings as settings_mod
from .widgets import FormCard, confirm
from .worker import run_job


class NotifyCard(FormCard):
    saved = Signal()

    def __init__(self, parent=None):
        super().__init__("Notifications (optional)",
                         "After a scan: new broken files, replacements that need attention, the safety brake, a "
                         "failing drive. Counts only, never file or show names.", label_width=110, parent=parent)
        self.ntfy_on, self.discord_on = QCheckBox(), QCheckBox()
        self.ntfy_server = QLineEdit()
        self.ntfy_topic = QLineEdit()
        self.ntfy_topic.setEchoMode(QLineEdit.Password)
        self.hook = QLineEdit()
        self.hook.setEchoMode(QLineEdit.Password)
        self.add_check("ntfy", self.ntfy_on, "Sends to an ntfy server (ntfy.sh or your own).")
        self.add("Server", self.ntfy_server, expand=True)
        self.add("Topic", self.ntfy_topic, "Anyone who knows the topic can read it on ntfy.sh: pick one hard to "
                                           "guess. Kept in Windows Credential Manager.", expand=True)
        self.add_check("Discord", self.discord_on, "Posts to a channel through a webhook (channel settings > "
                                                   "Integrations > Webhooks).")
        self.add("Webhook", self.hook, "Its address. Kept in Windows Credential Manager.", expand=True)
        ev = QHBoxLayout()
        ev.setSpacing(14)
        self.events = {}
        for k, label in (("on_corrupt", "New broken files"), ("on_attention", "Needs attention"),
                         ("on_brake", "Safety brake"), ("on_drive", "Failing drive")):
            self.events[k] = QCheckBox(label)
            ev.addWidget(self.events[k])
        ev.addStretch(1)
        self.add("Tell me about", ev, expand=True)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.test_btn = QPushButton("Send a test")
        self.test_btn.setToolTip("Sends a short test message with the saved settings")
        self.test_btn.clicked.connect(self.test)
        save = QPushButton("Save notification settings")
        save.setObjectName("primary")
        save.clicked.connect(self.save)
        self.status = QLabel("")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        row.addWidget(self.test_btn)
        row.addWidget(save)
        row.addWidget(self.status, 1)
        self.add("", row, expand=True)
        self._dirty = False
        for w in (self.ntfy_on, self.discord_on, *self.events.values()):
            w.clicked.connect(self._edited)
        for w in (self.ntfy_server, self.ntfy_topic, self.hook):
            w.textEdited.connect(self._edited)

    def _edited(self, *_):
        self._dirty = True

    def reload(self, s: dict, force: bool = False):
        if self._dirty and not force:                # unsaved edits survive the page's refreshes
            return
        n = s.get("notify") or {}
        self.ntfy_on.setChecked(bool(n.get("ntfy_on")))
        self.discord_on.setChecked(bool(n.get("discord_on")))
        self.ntfy_server.setText(n.get("ntfy_server") or "https://ntfy.sh")
        for k, box in self.events.items():
            box.setChecked(bool(n.get(k, True)))
        self.ntfy_topic.setText("")
        self.ntfy_topic.setPlaceholderText("saved" if notify.saved(notify.NTFY) else "a topic hard to guess")
        self.hook.setText("")
        self.hook.setPlaceholderText("saved" if notify.saved(notify.DISCORD) else "https://discord.com/api/webhooks/...")
        self._dirty = False

    def save(self) -> bool:
        server = self.ntfy_server.text().strip() or "https://ntfy.sh"
        if not credstore.origin_of(server):
            self.status.setText("The ntfy server needs a full http:// or https:// address.")
            return False
        import urllib.parse
        if urllib.parse.urlsplit(server).path.strip("/") or urllib.parse.urlsplit(server).query:
            self.status.setText("Enter only the server (https://ntfy.sh); the topic goes in its own field.")
            return False
        topic, hook = self.ntfy_topic.text().strip(), self.hook.text().strip()
        if self.ntfy_on.isChecked() and not topic and credstore.key_for(notify.NTFY, server)[1] != "ok":
            self.status.setText("Enter the ntfy topic (again, if the server changed).")
            return False
        if self.discord_on.isChecked() and not hook and not notify.saved(notify.DISCORD):
            self.status.setText("Enter the Discord webhook address.")
            return False
        s = settings_mod.load()
        was = s.get("notify") or {}
        turning_on = (self.ntfy_on.isChecked() and not was.get("ntfy_on")) or \
            (self.discord_on.isChecked() and not was.get("discord_on"))
        if turning_on and not confirm(
                self, "Notifications", "After each scan, FrameMedic will send a short message (counts only, never "
                                       "file or show names) to the service you chose. You can turn it off here "
                                       "at any time.\n\n"
                                       "Turn notifications on?", "Turn on"):
            return False
        try:
            notify.check(topic=topic or None, hook=hook or None)      # (both checked before either is saved)
            if topic:
                notify.save_ntfy(server, topic)
            if hook:
                notify.save_discord(hook)
        except (ValueError, OSError) as e:
            self.status.setText(f"Not saved: {e}.")
            return False
        n = s.setdefault("notify", {})
        n.update(ntfy_on=self.ntfy_on.isChecked(), ntfy_server=server, discord_on=self.discord_on.isChecked(),
                 **{k: box.isChecked() for k, box in self.events.items()})
        settings_mod.save(s)
        self._dirty = False
        self.reload(s, force=True)
        self.status.setText("Saved.")
        self.saved.emit()
        return True

    def test(self):
        if self._dirty:
            self.status.setText("Save first: a test uses the saved settings.")
            return
        s = settings_mod.load()
        if not ((s.get("notify") or {}).get("ntfy_on") or (s.get("notify") or {}).get("discord_on")):
            self.status.setText("Turn on ntfy or Discord and save first.")
            return
        self.status.setText("Sending...")
        run_job(self, lambda: notify.send(s, "FrameMedic test", "Notifications from FrameMedic work."),
                key="notify-test", busy=self.test_btn,
                on_done=lambda r: self.status.setText("; ".join(r) or "Nothing to send to."),
                on_fail=lambda e: self.status.setText("Couldn't send."))

"""0.4.0 #15: notifications to ntfy and Discord (no network: every request is a fake)."""
import logging
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, credstore, engine, notify, settings  # noqa: E402
from framemedic.clients import ApiError  # noqa: E402
from test_replace_rules import _Rules  # noqa: E402

HOOK = "https://discord.com/api/webhooks/123456789012345678/" + "AbC-dEf_" * 8
TOPIC = "fm-alerts-q7x2k9w4"


class _Vault(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._old_home = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-home-")     # (never the real data folder)
        for n in (notify.NTFY, notify.DISCORD):
            notify.forget(n)

    def tearDown(self):
        for n in (notify.NTFY, notify.DISCORD):
            notify.forget(n)
        if self._old_home is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old_home


class TestSaving(_Vault):

    def test_only_a_real_discord_webhook(self):
        notify.save_discord(HOOK)
        self.assertTrue(notify.saved(notify.DISCORD))
        for bad in ("http://discord.com/api/webhooks/1234567/" + "a" * 30,            # not https
                    "https://discord.com.evil.invalid/api/webhooks/1234567/" + "a" * 30,
                    "https://discord.com/api/webhooks/123/" + "a" * 30, "https://example.invalid/hook", ""):
            with self.assertRaises(ValueError):
                notify.save_discord(bad)

    def test_an_ntfy_topic_is_tied_to_its_server(self):
        notify.save_ntfy("https://ntfy.sh", TOPIC)
        self.assertEqual(credstore.key_for(notify.NTFY, "https://ntfy.sh")[0], TOPIC)
        self.assertEqual(credstore.key_for(notify.NTFY, "https://ntfy.example.invalid")[1], "moved")
        for bad in ("", "a b", "a/b", "x" * 65):
            with self.assertRaises(ValueError):
                notify.save_ntfy("https://ntfy.sh", bad)

    def test_exports_strip_them_but_a_topic_never_hides_folder_names(self):
        s = settings.load()
        names = [n for n, _l, _u in credstore.export_names(s)]
        self.assertIn(notify.NTFY, names)
        self.assertIn(notify.DISCORD, names)
        notify.save_ntfy("https://ntfy.sh", "movies")
        self.assertFalse(clients.shares_saved_key("D:\\Movies\\Film (2020)\\Film.mkv"))
        from framemedic import diagnostics
        self.assertIn("movies", diagnostics._secrets(s))

    def test_both_are_checked_before_either_is_saved(self):
        with self.assertRaises(ValueError):
            notify.check(topic="ok-topic", hook="https://example.invalid/x")
        self.assertFalse(notify.saved(notify.NTFY))


class TestSending(_Vault):

    def _s(self, **kw):
        s = settings.load()
        s["notify"].update(kw)
        return s

    def test_ntfy_and_discord_get_the_message(self):
        notify.save_ntfy("https://ntfy.sh", TOPIC)
        notify.save_discord(HOOK)
        with mock.patch.object(notify, "http_json") as h:
            out = notify.send(self._s(ntfy_on=True, discord_on=True), "FrameMedic: 2 new broken files", "Details")
        self.assertEqual(out, ["ntfy: sent", "Discord: sent"])
        (m1, u1, _h1, b1), (m2, u2, _h2, b2) = [c[0][:4] for c in h.call_args_list]
        self.assertEqual((m1, u1, b1["topic"], b1["title"]), ("POST", "https://ntfy.sh:443", TOPIC,
                                                                "FrameMedic: 2 new broken files"))
        self.assertEqual((m2, u2), ("POST", HOOK.replace("https://discord.com/", "https://discord.com/")))
        self.assertEqual(b2["allowed_mentions"], {"parse": []})
        self.assertIn("2 new broken files", b2["content"])

    def test_nothing_saved_or_moved_sends_nothing(self):
        with mock.patch.object(notify, "http_json") as h:
            self.assertEqual(notify.send(self._s(ntfy_on=True, discord_on=True), "t", "x"),
                             ["ntfy: not sent (nothing saved)", "Discord: not sent (nothing saved)"])
            notify.save_ntfy("https://ntfy.sh", TOPIC)
            self.assertIn("server address changed",
                          notify.send(self._s(ntfy_on=True, ntfy_server="https://other.invalid"), "t", "x")[0])
        h.assert_not_called()

    def test_a_failure_is_reported_without_the_secret(self):
        notify.save_discord(HOOK)
        with mock.patch.object(notify, "http_json", side_effect=ApiError("POST notify -> HTTP 404 Not Found", 404)), \
                self.assertLogs("framemedic", logging.INFO) as logs:
            out = notify.send(self._s(discord_on=True), "t", "x")
        self.assertEqual(out, ["Discord: not sent (POST notify -> HTTP 404 Not Found)"])
        self.assertNotIn("AbC-dEf_", "\n".join(logs.output))

    def test_the_message_is_counts_only(self):
        self.assertIsNone(notify.run_message({"new_corrupt": []}, 0, 0, {}))
        t, text = notify.run_message({"new_corrupt": ["D:\\Media\\TV\\Show\\a.mkv"] * 2, "brake_set": True}, 1, 1, {})
        self.assertEqual(t, "FrameMedic: 2 new broken files found")
        self.assertNotIn("Show", text)
        for words in ("safety brake", "1 replacement needs attention", "1 drive reports failing"):
            self.assertIn(words, text)
        self.assertIsNone(notify.run_message({"new_corrupt": ["x"]}, 0, 0, {"on_corrupt": False}))


class TestTheCard(_Rules):

    def setUp(self):
        super().setUp()
        for n in (notify.NTFY, notify.DISCORD):
            notify.forget(n)

    def test_turning_on_asks_and_the_webhook_never_reaches_settings(self):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("PySide6 not installed")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication.instance() or QApplication([])
        from framemedic.gui import card_notify
        card = card_notify.NotifyCard()
        card.reload(settings.load())
        card.discord_on.setChecked(True)
        card.hook.setText(HOOK)
        card._edited()
        with mock.patch.object(card_notify, "confirm", return_value=False) as ask:
            self.assertFalse(card.save())
        ask.assert_called_once()
        self.assertFalse(settings.load()["notify"]["discord_on"])
        with mock.patch.object(card_notify, "confirm", return_value=True):
            self.assertTrue(card.save())
        self.assertTrue(settings.load()["notify"]["discord_on"])
        self.assertTrue(notify.saved(notify.DISCORD))
        with open(os.path.join(os.environ["FRAMEMEDIC_HOME"], "settings.json"), encoding="utf-8") as f:
            self.assertNotIn("AbC-dEf_", f.read())
        card.deleteLater()
        app.processEvents()


class TestAfterAScan(_Rules):

    def test_off_sends_nothing_and_a_failure_never_breaks_the_run(self):
        with mock.patch.object(notify, "send") as send:
            self.assertEqual(engine.notify_run(self.con, self.ctx, {"new_corrupt": ["x"]}, 0), [])
            send.assert_not_called()
            self.ctx.settings["notify"]["discord_on"] = True
            send.side_effect = RuntimeError("boom")
            self.assertEqual(engine.notify_run(self.con, self.ctx, {"new_corrupt": ["x"]}, 0), [])
            send.side_effect = None
            send.return_value = ["Discord: sent"]
            self.assertEqual(engine.notify_run(self.con, self.ctx, {"new_corrupt": ["x"]}, 0), ["Discord: sent"])
            self.assertEqual(send.call_args[0][1], "FrameMedic: 1 new broken file found")


if __name__ == "__main__":
    unittest.main()

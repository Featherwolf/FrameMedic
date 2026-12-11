"""In-app updater: version compare, release parsing, verified download, exe swap."""
import hashlib
import io
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
os.environ.setdefault("FRAMEMEDIC_HOME", tempfile.mkdtemp(prefix="fm-upd-"))

from framemedic import updater  # noqa: E402

PREFIX = updater.DOWNLOAD_PREFIX


def release(version="9.9.9", exe_url=None, with_sha=True):
    assets = [{"name": "FrameMedic.exe", "size": 5, "browser_download_url": exe_url or PREFIX + f"v{version}/FrameMedic.exe"}]
    if with_sha:
        assets.append({"name": "FrameMedic.exe.sha256", "browser_download_url": PREFIX + f"v{version}/FrameMedic.exe.sha256"})
    return {"tag_name": f"v{version}", "body": "notes", "html_url": "https://example.invalid/r", "assets": assets}


class FakeResponse(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


class TestVersions(unittest.TestCase):
    def test_compare(self):
        self.assertTrue(updater.is_newer("0.1.10", "0.1.9"))
        self.assertTrue(updater.is_newer("v1.0.0", "0.9.9"))
        self.assertFalse(updater.is_newer("0.1.4", "0.1.4"))
        self.assertFalse(updater.is_newer("0.1.3", "0.1.4"))


class TestRelease(unittest.TestCase):
    def test_parse(self):
        info = updater.latest(fetch=lambda: release())
        self.assertEqual(info["version"], "9.9.9")
        self.assertTrue(info["exe_url"].startswith(PREFIX))

    def test_rejects_foreign_urls_and_missing_assets(self):
        with self.assertRaises(updater.UpdateError):
            updater.parse_release(release(exe_url="https://evil.example/FrameMedic.exe"))
        with self.assertRaises(updater.UpdateError):
            updater.parse_release(release(with_sha=False))

    def test_installer_assets_are_optional(self):
        self.assertEqual(updater.parse_release(release())["setup_url"], "")
        data = release()
        data["assets"] += [{"name": "FrameMedic-Setup.exe", "size": 9, "browser_download_url": PREFIX + "v9.9.9/FrameMedic-Setup.exe"},
                           {"name": "FrameMedic-Setup.exe.sha256", "browser_download_url": PREFIX + "v9.9.9/FrameMedic-Setup.exe.sha256"}]
        info = updater.parse_release(data)
        self.assertTrue(info["setup_url"].endswith("FrameMedic-Setup.exe"))
        data["assets"][2]["browser_download_url"] = "https://evil.example/FrameMedic-Setup.exe"
        with self.assertRaises(updater.UpdateError):
            updater.parse_release(data)

    def test_not_installed_when_running_from_source(self):
        self.assertIsNone(updater.install_dir())

    def test_sha_file(self):
        h = "a" * 64
        self.assertEqual(updater.expected_sha256(f"{h.upper()}  FrameMedic.exe\n"), h)
        with self.assertRaises(updater.UpdateError):
            updater.expected_sha256("not a checksum")


class TestPendingUpdate(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-upd-pend-")

    def tearDown(self):
        os.environ["FRAMEMEDIC_HOME"] = self._old

    def test_found_update_is_remembered_until_skipped(self):
        self.assertIsNone(updater.pending_update())
        info = updater.latest(fetch=lambda: release())          # v9.9.9
        self.assertEqual(updater.pending_update()["version"], info["version"])
        updater.skip_version(info["version"])
        self.assertIsNone(updater.pending_update())

    def test_not_pending_when_already_current(self):
        data = release("0.0.1")
        updater.latest(fetch=lambda: data)
        self.assertIsNone(updater.pending_update())


class TestDownload(unittest.TestCase):
    def _opener(self, payload: bytes, sha: str):
        def opener(url):
            return FakeResponse(f"{sha}  FrameMedic.exe".encode() if url.endswith(".sha256") else payload)
        return opener

    def test_verified_download(self):
        data = b"new exe bytes" * 1000
        info = updater.parse_release(release())
        seen = []
        p = updater.download(info, lambda d, t: seen.append((d, t)), opener=self._opener(data, hashlib.sha256(data).hexdigest()))
        with open(p, "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(seen[-1], (len(data), len(data)))

    def test_checksum_mismatch_keeps_nothing(self):
        info = updater.parse_release(release())
        with self.assertRaises(updater.UpdateError):
            updater.download(info, opener=self._opener(b"tampered", "0" * 64))
        self.assertFalse(any(n.endswith(".exe") for n in os.listdir(os.path.dirname(updater.paths.sub("updates")) + "/updates")))

    def test_setup_download(self):
        data = release()
        data["assets"] += [{"name": "FrameMedic-Setup.exe", "size": 9, "browser_download_url": PREFIX + "v9.9.9/FrameMedic-Setup.exe"},
                           {"name": "FrameMedic-Setup.exe.sha256", "browser_download_url": PREFIX + "v9.9.9/FrameMedic-Setup.exe.sha256"}]
        info = updater.parse_release(data)
        payload = b"setup bytes"
        p = updater.download(info, opener=self._opener(payload, hashlib.sha256(payload).hexdigest()), kind="setup")
        self.assertEqual(os.path.basename(p), "FrameMedic-Setup.exe")                 # a fixed name in a fresh folder
        with self.assertRaises(updater.UpdateError):
            updater.download(updater.parse_release(release()), kind="setup")      # no installer in release

    def test_cancel(self):
        info = updater.parse_release(release())
        ev = threading.Event()
        ev.set()
        with self.assertRaises(updater.UpdateError):
            updater.download(info, cancel=ev, opener=self._opener(b"x" * 10, hashlib.sha256(b"x" * 10).hexdigest()))


class TestApply(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cur = os.path.join(self.d, "FrameMedic.exe")
        with open(self.cur, "wb") as f:
            f.write(b"old")
        self.new = os.path.join(tempfile.mkdtemp(), "FrameMedic-9.9.9.exe")
        with open(self.new, "wb") as f:
            f.write(b"new")
        updater._verified[self.new] = hashlib.sha256(b"new").hexdigest()    # as download() records it

    def test_refuses_a_file_changed_after_verification(self):
        with open(self.new, "wb") as f:
            f.write(b"evil")
        with self.assertRaises(updater.UpdateError):
            updater.apply(self.new, self.cur, expected_sha=updater._sha256_of(self.cur))
        with open(self.cur, "rb") as f:
            self.assertEqual(f.read(), b"old")

    def test_refuses_a_file_that_was_never_verified(self):
        del updater._verified[self.new]
        with self.assertRaises(updater.UpdateError):
            updater.apply(self.new, self.cur, expected_sha=updater._sha256_of(self.cur))

    def test_swap(self):
        old = updater.apply(self.new, self.cur, expected_sha=updater._sha256_of(self.cur))
        with open(self.cur, "rb") as f:
            self.assertEqual(f.read(), b"new")
        with open(old, "rb") as f:
            self.assertEqual(f.read(), b"old")

    def test_rollback_when_new_file_missing(self):
        os.remove(self.new)
        with self.assertRaises(OSError):
            updater.apply(self.new, self.cur, expected_sha=updater._sha256_of(self.cur))
        with open(self.cur, "rb") as f:
            self.assertEqual(f.read(), b"old")


_FAKE_EXE_VERSION = None


def setUpModule():
    """The tests' exe files are stand-ins without Windows version information."""
    global _FAKE_EXE_VERSION
    from unittest import mock as _mock
    from framemedic import updater as _u
    # the installed stand-in (FrameMedic.exe, FrameMedic-Portable.exe) is this version; any other stand-in (a download) a newer one
    _FAKE_EXE_VERSION = _mock.patch.object(
        _u, "_installed_version",
        side_effect=lambda p: _u.__version__ if __import__("os").path.basename(p).lower() in ("framemedic.exe", "framemedic-portable.exe")
        else "99.9.9")
    _FAKE_EXE_VERSION.start()
    global _FAKE_EXE_KIND                        # stand-ins: an installer by its name, anything else the app
    _FAKE_EXE_KIND = _mock.patch.object(
        _u, "_exe_kind", side_effect=lambda p: "setup" if "setup" in __import__("os").path.basename(p).lower() else "app")
    _FAKE_EXE_KIND.start()


def tearDownModule():
    _FAKE_EXE_VERSION.stop()
    _FAKE_EXE_KIND.stop()


if __name__ == "__main__":
    unittest.main()

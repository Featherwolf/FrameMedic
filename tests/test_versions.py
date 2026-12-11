"""In-app release notes, the list of versions to go back to, and beta updates."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)
sys.path.insert(0, os.path.dirname(__file__))

from framemedic import updater, whatsnew  # noqa: E402
from test_updater import release  # noqa: E402

LOG = """# Changelog

## 0.2.0

- Safer replacements.

## 0.1.17

- Sidebar rows.

## 0.1.16

- Refresh button.
"""


class TestWhatsNew(unittest.TestCase):
    def test_sections(self):
        self.assertEqual([v for v, _ in whatsnew.sections(LOG)], ["0.2.0", "0.1.17", "0.1.16"])

    def test_fresh_install_shows_this_version_only(self):
        self.assertEqual([v for v, _ in whatsnew.notes_since(None, "0.2.0", LOG)], ["0.2.0"])

    def test_update_shows_everything_since(self):
        self.assertEqual([v for v, _ in whatsnew.notes_since("0.1.16", "0.2.0", LOG)], ["0.2.0", "0.1.17"])

    def test_beta_shows_the_notes_of_its_release(self):
        self.assertEqual([v for v, _ in whatsnew.notes_since(None, "0.2.0-beta.1", LOG)], ["0.2.0"])
        self.assertEqual([v for v, _ in whatsnew.notes_since("0.1.17", "0.2.0-beta.2", LOG)], ["0.2.0"])

    def test_bundled_changelog_has_this_version(self):
        from framemedic import __version__
        self.assertTrue(whatsnew.notes_since(None, __version__), "CHANGELOG.md needs a section for this version")


class TestReleases(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = tempfile.mkdtemp(prefix="fm-ver-")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("FRAMEMEDIC_HOME", None)
        else:
            os.environ["FRAMEMEDIC_HOME"] = self._old

    def _list(self):
        beta = release("0.2.0-beta.1")
        beta["prerelease"] = True
        draft = release("0.1.14")
        draft["draft"] = True
        broken = release("0.1.0", with_sha=False)
        return [release("0.1.16"), beta, release("0.1.17"), draft, broken]

    def test_lists_installable_published_versions_newest_first(self):
        rels = updater.releases(fetch=self._list)
        self.assertEqual([r["version"] for r in rels], ["0.2.0-beta.1", "0.1.17", "0.1.16"])
        self.assertTrue(rels[0]["prerelease"])

    def test_betas_only_when_asked(self):
        rels = self._list()
        updater.releases = (lambda orig: (lambda fetch=None: orig(fetch=lambda: rels)))(updater.releases)
        try:
            self.assertEqual(updater.latest(include_betas=True)["version"], "0.2.0-beta.1")
        finally:
            import importlib
            importlib.reload(updater)

    def test_going_back_skips_the_version_left(self):
        updater._save_state(latest={"version": "0.2.0"})
        updater.skip_version("0.2.0")
        self.assertIsNone(updater.pending_update())


if __name__ == "__main__":
    unittest.main()

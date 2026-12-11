"""Custom tool locations: files, folders, 'bin' subfolders, broken paths."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import advisor, proc  # noqa: E402


class TestToolLocations(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="fm-tools-")
        os.makedirs(os.path.join(self.d, "bin"))
        for n in ("ffmpeg.exe", "ffprobe.exe"):
            open(os.path.join(self.d, "bin", n), "wb").close()

    def test_exe_folder_and_bin_folder(self):
        exe = os.path.join(self.d, "bin", "ffmpeg.exe")
        self.assertEqual(proc.resolve_configured("ffmpeg", exe), exe)
        self.assertEqual(proc.resolve_configured("ffmpeg", os.path.join(self.d, "bin")), exe)
        self.assertEqual(proc.resolve_configured("ffmpeg", self.d), exe)             # finds bin\
        self.assertEqual(proc.resolve_configured("ffmpeg", f'"{self.d}"'), exe)       # pasted with quotes
        self.assertEqual(proc.resolve_configured("smartctl", self.d), "")
        self.assertEqual(proc.resolve_configured("ffmpeg", ""), "")

    def test_custom_wins_and_sibling(self):
        exe = os.path.join(self.d, "bin", "ffmpeg.exe")
        self.assertEqual(proc.find_tool("ffmpeg", self.d), exe)
        self.assertEqual(proc.sibling(exe, "ffprobe"), os.path.join(self.d, "bin", "ffprobe.exe"))
        self.assertEqual(proc.sibling(exe, "smartctl"), "")

    def test_report_flags_broken_location(self):
        rep = proc.tool_report({"ffmpeg": os.path.join(self.d, "nope"), "ffprobe": "", "smartctl": ""},
                               check_versions=False)
        self.assertIn("doesn't contain ffmpeg.exe", rep["ffmpeg"]["custom_problem"])
        self.assertNotEqual(rep["ffmpeg"]["source"], "custom")
        rep = proc.tool_report({"ffmpeg": self.d, "ffprobe": "", "smartctl": ""}, check_versions=False)
        self.assertEqual(rep["ffmpeg"]["source"], "custom")
        self.assertEqual(rep["ffmpeg"]["custom_problem"], "")

    def test_version_major(self):
        self.assertEqual(advisor._major("ffmpeg version n4.4-80-gbf87bdd3f6 Copyright"), "4")
        self.assertEqual(advisor._major("ffprobe version 8.0.1-essentials_build"), "8")
        self.assertEqual(advisor._major(""), "")


if __name__ == "__main__":
    unittest.main()

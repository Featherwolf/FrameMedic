"""Choosing the decoding device."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, gpu  # noqa: E402

FAKE = [{"index": 0, "name": "Onboard", "label": "Onboard", "vram_mb": 128},
        {"index": 1, "name": "Big GPU", "label": "Big GPU", "vram_mb": 6000}]


class TestDevice(unittest.TestCase):
    def setUp(self):
        self._old = gpu._cache
        gpu._cache = [dict(a) for a in FAKE]

    def tearDown(self):
        gpu._cache = self._old

    def test_choices_offer_each_gpu_when_there_are_several(self):
        vals = [v for v, _t in gpu.choices()]
        self.assertEqual(vals, ["|", "d3d11va|", "d3d11va|Onboard", "d3d11va|Big GPU", "dxva2|"])

    def test_missing_gpu_falls_back_to_default(self):
        self.assertEqual(gpu.index_of("Big GPU"), 1)
        self.assertIsNone(gpu.index_of("Gone GPU"))
        self.assertIsNone(gpu.index_of(""))

    def _cmd(self, hwaccel, device):
        cfg = {"general": {"ffmpeg": "ffmpeg"}, "content": {},
               "checks": {"hwaccel": hwaccel, "hwaccel_device": device, "decode_threads": 2, "segment_timeout": 60},
               "thresholds": {"ignore_patterns": [], "audio_errors_forgiven_per_segment": 2, "min_frame_ratio": 0.5}}
        with mock.patch.object(checks, "run_tool", return_value=(0, "", "", False)) as rt:
            checks.decode_segment(cfg, "x.mkv", 10, 2, 0)
        return rt.call_args[0][0]

    def test_ffmpeg_gets_the_chosen_adapter(self):
        cmd = self._cmd("d3d11va", "Big GPU")
        self.assertEqual(cmd[cmd.index("-hwaccel") + 1], "d3d11va")
        self.assertEqual(cmd[cmd.index("-hwaccel_device") + 1], "1")
        self.assertNotIn("-hwaccel_device", self._cmd("d3d11va", ""))
        self.assertNotIn("-hwaccel", self._cmd("", ""))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_real_enumeration_doesnt_crash(self):
        gpu._cache = None
        for a in gpu.adapters():
            self.assertIsInstance(a["index"], int)
            self.assertTrue(a["label"])


if __name__ == "__main__":
    unittest.main()

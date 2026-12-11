"""0.2.1: Dolby Vision profile 7 remuxes made ffmpeg 7/8 print "PPS changed between slices", which was
counted as damage."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from framemedic import checks, settings, store  # noqa: E402

# ffmpeg 8.0 decoding 10 s of a Dolby Vision profile 7 remux after a seek (plain and level-tagged output)
FFMPEG8_DV7 = ("[hevc @ 0000000002a1c640] PPS changed between slices.\n"
               "    Last message repeated 6 times\n"
               "[hevc @ 0000000002a18b40] PPS changed between slices.\n"
               "    Last message repeated 6 times\n")
FFMPEG8_DV7_TAGGED = ("[hevc @ 0000000002a1c640] [error] PPS changed between slices.\n"
                      "[hevc @ 0000000002a1c640] [error] Last message repeated 6 times\n"
                      "[hevc @ 0000000002918f00] [error] First slice in a frame missing.\n")


class TestDolbyVisionMessage(unittest.TestCase):
    def test_not_counted_as_damage(self):
        cfg = settings.load(os.path.join(tempfile.mkdtemp(), "none.json"))
        self.assertEqual(checks.count_errors(FFMPEG8_DV7, cfg), [])
        self.assertEqual(checks.count_errors(FFMPEG8_DV7_TAGGED, cfg), [])

    def test_real_damage_still_counts(self):
        cfg = settings.load(os.path.join(tempfile.mkdtemp(), "none.json"))
        err = FFMPEG8_DV7 + "[hevc @ 0000] Invalid NAL unit size (1234 > 567).\n"
        self.assertEqual(len(checks.count_errors(err, cfg)), 1)


class TestSavedIgnoreList(unittest.TestCase):
    def _saved(self, th: dict) -> str:
        p = os.path.join(tempfile.mkdtemp(), "settings.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"thresholds": th}, fh)
        return p

    def test_a_list_saved_before_021_gets_the_new_pattern(self):
        old = list(settings.DEFAULT_IGNORE_PATTERNS[:9]) + ["my own pattern"]
        s = settings.load(self._saved({"ignore_patterns": old}))
        self.assertIn("PPS changed between slices", s["thresholds"]["ignore_patterns"])
        self.assertIn("my own pattern", s["thresholds"]["ignore_patterns"])

    def test_a_pattern_you_removed_after_seeing_it_stays_removed(self):
        seen = list(settings.DEFAULT_IGNORE_PATTERNS)
        mine = [p for p in seen if p != "PPS changed between slices"]
        s = settings.load(self._saved({"ignore_patterns": mine, "ignore_builtins_seen": seen}))
        self.assertNotIn("PPS changed between slices", s["thresholds"]["ignore_patterns"])


class TestRepairV5(unittest.TestCase):
    def test_count_based_verdicts_are_checked_again(self):
        db = os.path.join(tempfile.mkdtemp(prefix="fm-db5-"), "library.db")
        con = store.connect(db)
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_detail, verdict) "
                    "VALUES('new.mkv', 'new.mkv', 'r', 1, 1, 'ok', 'corrupt', "
                    "'126 decode errors e.g. [hevc @ 0000] PPS changed between slices.', 'corrupt')")
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, deep_status, deep_detail, verdict) "
                    "VALUES('real.mkv', 'real.mkv', 'r', 1, 1, 'ok', 'corrupt', 'no frames decode at 3.0min', 'corrupt')")
        con.execute("INSERT INTO actions(pkey, path, status, stage, new_path, created, updated) "
                    "VALUES('old.mkv', 'old.mkv', 'needs_attention', 'searched', 'new.mkv', 0, 0)")
        con.execute("INSERT INTO actions(pkey, path, status, stage, new_path, imported, created, updated) "
                    "VALUES('imp.mkv', 'imp.mkv', 'needs_attention', 'searched', 'new.mkv', 1, 0, 0)")
        con.execute("PRAGMA user_version=4")
        con.commit()
        con.close()
        con = store.connect(db)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 5)
        self.assertIsNone(con.execute("SELECT deep_status FROM files WHERE pkey='new.mkv'").fetchone()[0])
        self.assertEqual(con.execute("SELECT verdict FROM files WHERE pkey='real.mkv'").fetchone()[0], "corrupt")
        st = dict(con.execute("SELECT pkey, status FROM actions").fetchall())
        self.assertEqual(st, {"old.mkv": "replaced", "imp.mkv": "needs_attention"})   # imports stay as they were
        con.close()


class TestOtherFormats(unittest.TestCase):
    def setUp(self):
        self.cfg = settings.load(os.path.join(tempfile.mkdtemp(), "none.json"))

    def test_ffmpeg8_audio_messages_after_a_jump_get_the_audio_allowance(self):
        # a DVD-era AVI (AC3) and MPEG (MP2) after a jump into the file, as ffmpeg 8 reports it
        avi = ("[aist#0:1/ac3 @ 000000000282a200] [dec:ac3 @ 0000000002bbeb80] [error] Error submitting packet "
               "to decoder: Invalid data found when processing input\n")
        mpg = ("[mp2 @ 00000000010bea80] [error] Header missing\n"
               "[aist#0:2/mp2 @ 00000000010ba200] [dec:mp2 @ 0000000002a68640] [error] Error submitting packet to "
               "decoder: Invalid data found when processing input\n")
        self.assertEqual(checks.count_errors(avi, self.cfg), [])
        self.assertEqual(checks.count_errors(mpg, self.cfg), [])
        self.assertEqual(len(checks.count_errors(avi * 5, self.cfg)), 3)     # more than the allowance still counts

    def test_hevc_open_gop_jump_message_is_ignored(self):
        err = ("[hevc @ 0000000002851e40] [error] Could not find ref with POC 19\n"
               "[hevc @ 0000000002851e40] [error] Error constructing the frame RPS.\n")
        self.assertEqual(checks.count_errors(err, self.cfg), [])

    def test_drm_protected_file_is_reported_not_corrupt(self):
        from unittest import mock
        out = json.dumps({"format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "1300"},
                          "streams": [{"index": 0, "codec_type": "audio", "codec_name": "aac", "codec_tag_string": "drms",
                                       "channels": 2},
                                      {"index": 1, "codec_type": "video", "codec_name": None,
                                       "codec_tag_string": "drmi", "width": 640, "height": 480}]})
        with mock.patch.object(checks, "run_tool", return_value=(0, out, "", False)), \
                mock.patch.object(checks, "zero_blocks_sampled", return_value={"zero": 0, "sampled": 16}):
            r = checks.probe(settings.engine_config(self.cfg, {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}), "x.m4v")
        self.assertEqual(r["status"], "suspect")
        self.assertIn("DRM", r["detail"])
        d = checks.deep_check(self.cfg, "x.m4v", 1300, r["info"], True)
        self.assertEqual(d["status"], "suspect")

    def test_a_video_format_ffmpeg_cant_decode_is_suspect_not_corrupt(self):
        info = {"video": ["None 640x480"], "video_index": 1, "fps": 25, "video_duration": 1300}
        self.assertEqual(checks.deep_check(self.cfg, "x.mkv", 1300, info, True)["status"], "suspect")


if __name__ == "__main__":
    unittest.main()

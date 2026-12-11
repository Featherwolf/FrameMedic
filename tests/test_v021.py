"""0.2.1: Dolby Vision profile 7 remuxes made ffmpeg 7/8 print "PPS changed between slices", which was
counted as damage."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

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
        self.assertGreaterEqual(con.execute("PRAGMA user_version").fetchone()[0], 5)
        self.assertIsNone(con.execute("SELECT deep_status FROM files WHERE pkey='new.mkv'").fetchone()[0])
        self.assertEqual(con.execute("SELECT verdict FROM files WHERE pkey='real.mkv'").fetchone()[0], "corrupt")
        st = dict(con.execute("SELECT pkey, status FROM actions").fetchall())
        # replacements are left alone: a paused item stays paused (for the whole item) until its new copy
        # passes the new check
        self.assertEqual(st, {"old.mkv": "needs_attention", "imp.mkv": "needs_attention"})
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



def _box(typ: bytes, payload: bytes = b"") -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + typ + payload


class TestDrmInsideTheFile(unittest.TestCase):
    def _mp4(self, moov_payload: bytes) -> str:
        p = os.path.join(tempfile.mkdtemp(), "x.mp4")
        with open(p, "wb") as fh:
            fh.write(_box(b"ftyp", b"isom" + b"\0" * 4) + _box(b"mdat", b"\x11" * 5000) + _box(b"moov", moov_payload))
        return p

    def test_encrypted_sample_entry_is_found_even_with_the_moov_at_the_end(self):
        stsd = _box(b"stsd", b"\0" * 8 + _box(b"encv", b"\0" * 78 + _box(b"sinf", _box(b"frma", b"avc1"))))
        self.assertTrue(checks.mp4_drm(self._mp4(_box(b"trak", stsd))))

    def test_a_title_that_happens_to_contain_the_letters_isnt_drm(self):
        udta = _box(b"udta", _box(b"\xa9nam", b"\0\0\0\x10" + b"Sinful encvoy title"))
        self.assertFalse(checks.mp4_drm(self._mp4(udta)))

    def test_ffprobe_44_shows_the_original_tag_but_the_file_says_encrypted(self):
        from unittest import mock
        stsd = _box(b"stsd", b"\0" * 8 + _box(b"encv", b"\0" * 78 + _box(b"sinf", _box(b"frma", b"avc1"))))
        path = self._mp4(_box(b"trak", stsd))
        out = json.dumps({"format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "1300"},
                          "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264",
                                       "codec_tag_string": "avc1", "width": 640, "height": 480},
                                      {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2}]})
        cfg = settings.engine_config(settings.load(os.path.join(tempfile.mkdtemp(), "n.json")),
                                     {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"})
        with mock.patch.object(checks, "run_tool", return_value=(0, out, "", False)):
            r = checks.probe(cfg, path)
        self.assertEqual(r["status"], "suspect")
        self.assertTrue(r["info"]["drm"])
        self.assertEqual(checks.deep_check(cfg, path, 1300, r["info"], True)["status"], "suspect")

    def test_drm_with_only_cover_art_is_not_called_corrupt(self):
        cfg = settings.load(os.path.join(tempfile.mkdtemp(), "n.json"))
        info = {"video": [], "video_index": None, "drm": True}
        self.assertEqual(checks.deep_check(cfg, "x.m4v", 1300, info, True)["status"], "suspect")


class TestSavedIgnoreListEdges(unittest.TestCase):
    def _load(self, th: dict) -> dict:
        p = os.path.join(tempfile.mkdtemp(), "settings.json")
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"thresholds": th}, fh)
        return settings.load(p)

    def test_no_case_duplicates(self):
        old = list(settings.DEFAULT_IGNORE_PATTERNS[:9]) + ["pps CHANGED between slices"]
        pats = self._load({"ignore_patterns": old})["thresholds"]["ignore_patterns"]
        self.assertEqual(sum(1 for x in pats if x.lower() == "pps changed between slices"), 1)

    def test_an_unreadable_marker_doesnt_break_loading(self):
        for bad in (5, [["x"]], "text", None, []):
            s = self._load({"ignore_patterns": ["a"], "ignore_builtins_seen": bad})
            self.assertIn("PPS changed between slices", s["thresholds"]["ignore_patterns"])

    def test_a_removal_after_the_first_save_from_defaults_stays_removed(self):
        p = os.path.join(tempfile.mkdtemp(), "settings.json")
        s = settings.load(p)
        settings.save(s, p)                                 # first save, straight from the defaults
        s = settings.load(p)
        s["thresholds"]["ignore_patterns"].remove("PPS changed between slices")
        settings.save(s, p)
        self.assertNotIn("PPS changed between slices", settings.load(p)["thresholds"]["ignore_patterns"])


if __name__ == "__main__":
    unittest.main()

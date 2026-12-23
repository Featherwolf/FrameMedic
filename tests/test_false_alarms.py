"""0.2.1-beta.2: good files judged corrupt or suspect, found in a real library with ffmpeg 8, and the real damage
that must still be caught. The ffmpeg output below is copied from real runs (addresses kept, names neutral)."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, proc, settings, store  # noqa: E402


_readable = mock.patch.object(checks, "read_fault", return_value=None)


def setUpModule():
    _readable.start()       # the files named here don't exist: only what ffmpeg says about them is judged


def tearDownModule():
    _readable.stop()


def _json(*streams) -> str:
    """ffprobe's stream list: (index, codec_type, codec_name[, attached_pic])."""
    return json.dumps({"streams": [{"index": st[0], "codec_type": st[1], "codec_name": st[2],
                                    "disposition": {"attached_pic": int(len(st) > 3 and st[3])}} for st in streams]})


def _is_stream_list(cmd) -> bool:
    return any("stream=index,codec_type,codec_name" in str(x) for x in cmd)


def _cfg():
    return settings.engine_config(settings.load(os.path.join(tempfile.mkdtemp(), "none.json")),
                                  {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"})


OPENED = ("[info] Input #0, matroska,webm, from 'x.mkv':\n"
          "[info]   Duration: 00:22:30.00, start: 0.000000, bitrate: 9000 kb/s\n"
          "[info]   Stream #0:0: Video: h264 (High), yuv420p(tv, bt709, progressive), 1920x1080, 23.98 fps (default)\n"
          "[info]   Stream #0:1(eng): Audio: dts (DTS-HD MA), 48000 Hz, 5.1(side), s32p (24 bit) (default)\n"
          "[info]   Stream #0:2(eng): Subtitle: hdmv_pgs_subtitle (pgssub)\n"
          "[info]   Stream #0:3: Video: png, rgb24, 600x800 (attached pic)\n")
# a cover picture that is really a JPEG stored as PNG, and a broken subtitle bitmap: ffmpeg looks at both while
# opening the file, before every sample
COVER_AND_SUBS = ("[png @ 00000000026d1200] [error] Invalid PNG signature 0xFFD8FFE100BC4578.\n"
                  "[pgssub @ 0000000000ee1540] [error] Bitmap dimensions (648x67) invalid.\n"
                  "[matroska,webm @ 0000000002a00000] [warning] Could not find codec parameters for stream 3 "
                  "(Video: png, none): unspecified size\n")
# an MP3 track whose first frames have no header (fine to play): said while opening, for every sample
MP3_START = "[mp3float @ 00000000026bbf80] [error] Header missing\n" * 4


class TestSaidWhileOpening(unittest.TestCase):
    def test_split(self):
        opening, rest = checks.split_open(COVER_AND_SUBS + OPENED + "[h264 @ 0] [error] x\n")
        self.assertIn("Invalid PNG", opening)
        self.assertNotIn("Invalid PNG", rest)
        self.assertIn("[h264 @ 0] [error] x", rest)
        self.assertEqual(checks.split_open("[h264 @ 0] [error] the file didn't open\n"),
                         ("", "[h264 @ 0] [error] the file didn't open\n"))

    def test_a_sample_doesnt_count_what_was_said_while_opening(self):
        cfg = _cfg()
        err = MP3_START + OPENED
        with mock.patch.object(checks, "run_tool", return_value=(0, "frame=144\n", err, False)):
            r = checks.decode_segment(cfg, "x.mkv", 600, 6, 0, hw=False, vcodec="h264")
        self.assertEqual(r["errors"], 0)
        self.assertIn("Header missing", r["open"])

    def test_the_whole_check_counts_it_once(self):
        cfg = _cfg()
        cfg["content"] = {}
        seg = MP3_START * 3 + OPENED            # 12 messages at the start of the file, every time it's opened
        pre = MP3_START * 3 + OPENED + "[fatal] At least one output file must be specified\n"

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", pre, False
            return 0, "frame=144\n", seg, False
        info = {"video_index": 0, "fps": 24.0, "video": ["h264 1920x1080"], "video_duration": 1350}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            r = checks.deep_check(cfg, "x.mkv", 1350.0, info, True)
        # 12 audio messages once, less the allowance: suspect at most, never corrupt (0.2.0: 22 = corrupt)
        self.assertEqual((r["status"], r["errors"]), ("suspect", 10))
        self.assertIn("audio decode errors", r["detail"])

    def test_the_containers_own_opening_messages_count_once(self):
        cfg = _cfg()
        cfg["content"] = {}
        ebml = "[matroska,webm @ 00000000026b8b40] [error] 0x00 at pos 21381768952 (0x4fa73e6f8) invalid as first " \
               "byte of an EBML number\n"
        mov = "[mov,mp4,m4a,3gp,3g2,mj2 @ 0000000002a00000] [error] stream 1, offset 0x5f3e1: partial file\n"
        pre = (ebml + mov) * 3 + OPENED + "[fatal] At least one output file must be specified\n"

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", pre, False
            return 0, "frame=144\n", (ebml + mov) * 3 + OPENED, False
        info = {"video_index": 0, "fps": 24.0, "video": ["h264 1920x1080"], "video_duration": 1350,
                "container": "matroska,webm"}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            r = checks.deep_check(cfg, "x.mkv", 1350.0, info, True)
        self.assertEqual((r["status"], r["errors"]), ("suspect", 6))

    def test_cover_art_and_subtitles_dont_count(self):
        cfg = _cfg()
        self.assertEqual(checks.count_errors(COVER_AND_SUBS, cfg, "h264"), [])
        # ffmpeg 7+ subtitle stream lines too
        self.assertEqual(checks.count_errors("[sist#0:2/hdmv_pgs_subtitle @ 0] [dec:pgssub @ 1] [error] Error "
                                             "submitting packet to decoder: Invalid data\n", cfg, "h264"), [])

    def test_picture_messages_count_when_the_video_is_pictures(self):
        cfg = _cfg()
        err = "[mjpeg @ 0000000002a3c040] [error] bits 152 is invalid\n" * 3
        self.assertEqual(checks.count_errors(err, cfg, "h264"), [])
        self.assertEqual(len(checks.count_errors(err, cfg, "mjpeg")), 3)


class TestEchoes(unittest.TestCase):
    def test_ffmpeg8_echo_counts_once(self):
        cfg = _cfg()
        cfg["thresholds"]["audio_errors_forgiven_per_segment"] = 0
        err = ("[mp3float @ 0000000002997400] [error] Header missing\n"
               "[aist#0:1/mp3 @ 000000000268a680] [dec:mp3float @ 00000000029af0c0] [error] Error submitting packet "
               "to decoder: Invalid data found when processing input\n")
        self.assertEqual(len(checks.count_errors(err, cfg)), 1)
        self.assertEqual(len(checks.count_errors(err * 3, cfg)), 3)

    def test_older_ffmpeg_echo_counts_once(self):
        cfg = _cfg()
        cfg["thresholds"]["audio_errors_forgiven_per_segment"] = 0
        err = ("[mp3float @ 00000000011e10c0] [error] Header missing\n"
               "[error] Error while decoding stream #0:1: Invalid data found when processing input\n")
        self.assertEqual(len(checks.count_errors(err, cfg)), 1)

    def test_an_echo_without_a_reason_still_counts(self):
        cfg = _cfg()
        err = ("[vist#0:0/h264 @ 0000000002a00000] [dec:h264 @ 0000000002a10000] [error] Error submitting packet to "
               "decoder: Invalid data found when processing input\n")
        self.assertEqual(len(checks.count_errors(err, cfg)), 1)

    def test_an_echo_of_an_ignored_message_is_ignored(self):
        cfg = _cfg()
        err = ("[hevc @ 0000000002a1c640] [error] PPS changed between slices.\n"
               "[vist#0:0/hevc @ 0000000002a00000] [dec:hevc @ 0000000002a10000] [error] Error submitting packet to "
               "decoder: Invalid data found when processing input\n")
        self.assertEqual(checks.count_errors(err, cfg), [])


class TestDamageStillCounts(unittest.TestCase):
    """Messages from damaged copies of clean clips (bytes changed inside the picture's or the sound's data)."""
    H264 = ("[h264 @ 000000000293a840] [error] Invalid NAL unit size (38120 > 8413).\n"
            "[h264 @ 000000000293a840] [error] Error splitting the input into NAL units.\n"
            "[h264 @ 0000000002968380] [error] error while decoding MB 52 30, bytestream -7\n"
            "[h264 @ 0000000002968380] [error] concealing 1271 DC, 1271 AC, 1271 MV errors in P frame\n")
    HEVC = ("[hevc @ 0000000002a8e600] [error] Invalid NAL unit size (1871 > 1009).\n"
            "[hevc @ 0000000002a8e600] [error] Error parsing NAL unit #2.\n"
            "[hevc @ 0000000002b0f940] [error] CABAC_MAX_BIN : 0\n")
    AAC = ("[aac @ 0000000002790fc0] [error] Number of bands (74) exceeds limit (49).\n"
           "[aist#0:1/aac @ 0000000002800000] [dec:aac @ 0000000002810000] [error] Error submitting packet to decoder: "
           "Invalid data found when processing input\n"
           "[aac @ 0000000002790fc0] [error] invalid band type\n"
           "[aac @ 0000000002790fc0] [error] TNS filter order 13 is greater than maximum 12.\n"
           "[aac @ 0000000002790fc0] [error] Input buffer exhausted before END element found\n")

    def test_picture_damage_counts_in_full(self):
        cfg = _cfg()
        self.assertEqual(len(checks.count_errors(self.H264, cfg, "h264")), 4)
        self.assertEqual(len(checks.count_errors(self.HEVC, cfg, "hevc")), 3)

    def test_sound_damage_counts_beyond_the_allowance(self):
        cfg = _cfg()
        t = checks.tally(self.AAC * 3, cfg, "hevc")
        self.assertEqual(t["video"], [])
        self.assertEqual(len(t["audio"]), 12 - 2)       # 4 reasons x 3 (echoes don't count), less the allowance

    def _deep(self, seg_err):
        cfg = _cfg()
        cfg["content"] = {}

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", OPENED, False
            return 0, "frame=144\n", OPENED + seg_err, False
        info = {"video_index": 0, "fps": 24.0, "video": ["h264 1920x1080"], "video_duration": 1350}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            return checks.deep_check(cfg, "x.mkv", 1350.0, info, True)

    def test_picture_damage_is_corrupt(self):
        r = self._deep(self.H264)
        self.assertEqual((r["status"], r.get("basis")), ("corrupt", "errors"))

    def test_sound_damage_alone_is_suspect_not_corrupt(self):
        r = self._deep(self.AAC * 4)
        self.assertEqual(r["status"], "suspect")
        self.assertTrue(r["detail"].startswith(f"{r['errors']} audio decode errors e.g. [aac"))

    def test_a_little_picture_damage_with_much_sound_damage_is_corrupt(self):
        r = self._deep(self.AAC * 2 + "[h264 @ 0000000002968380] [error] error while decoding MB 52 30\n")
        self.assertEqual(r["status"], "corrupt")


class TestMissingSetup(unittest.TestCase):
    """A Dolby Vision MP4 ("dvhe") carries its setup only now and then: after a jump the decoder says
    "PPS id out of range: 0" until it sees it. Decoded again with the start of the file first, it's clean."""
    SETUP = "[hevc @ 0000000002b801c0] [error] PPS id out of range: 0\n" * 48

    def _deep_frames(self, primed_frames):
        """The setup messages again, and a primed decode that stops after `primed_frames` frames."""
        cfg = _cfg()
        cfg["content"] = {}

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", OPENED, False
            if "concat" in cmd:
                with open(cmd[cmd.index("-i") + 1], encoding="utf-8") as fh:
                    one = fh.read().count("inpoint") == 1
                return 0, "frame=12\n" if one else f"frame={primed_frames}\n", OPENED, False
            return 0, "frame=144\n", OPENED + self.SETUP, False
        info = {"video_index": 0, "fps": 24.0, "video": ["hevc 3840x2160"], "video_duration": 1800}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            return checks.deep_check(cfg, "x.mp4", 1800.0, info, True), None

    def _deep(self, primed_err):
        cfg = _cfg()
        cfg["content"] = {}
        calls = []

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", OPENED, False
            primed = "concat" in cmd
            calls.append(primed)
            if primed:
                with open(cmd[cmd.index("-i") + 1], encoding="utf-8") as fh:
                    entries = fh.read().count("inpoint")
                # the first half second alone (12 frames), then that plus the sample
                return 0, "frame=12\n" if entries == 1 else "frame=162\n", OPENED + primed_err, False
            return 0, "frame=107\n", OPENED + self.SETUP, False
        info = {"video_index": 0, "fps": 24.0, "video": ["hevc 3840x2160"], "video_duration": 1800}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            return checks.deep_check(cfg, "x.mp4", 1800.0, info, True), calls

    def test_decoded_again_with_its_setup(self):
        r, calls = self._deep("")
        self.assertEqual(r["status"], "ok")
        self.assertIn(True, calls)

    def test_real_damage_still_shows_after_priming(self):
        r, _ = self._deep(TestDamageStillCounts.HEVC * 2)
        self.assertEqual(r["status"], "corrupt")


class TestAudioThisFfmpegCantDecode(unittest.TestCase):
    """A TrueHD track using a feature ffmpeg 8 hasn't implemented (ffmpeg 4.4 decodes it): every packet fails,
    and the decoder never producing sound kept ffmpeg reading to the end of the file for every sample
    (0.2.0 counted 49,995,163 errors)."""
    PRE = ("[truehd @ 00000000026dae00] [warning] Assignment of matrix channel 0 to invalid output channel -22 is not "
           "implemented. Update your FFmpeg version to the newest one from Git. If the problem still occurs, it means "
           "that your file has a feature which has not been implemented.\n"
           "[truehd @ 00000000026dae00] [warning] If you want to help, upload a sample of this file to "
           "https://streams.videolan.org/upload/ and contact the ffmpeg-devel mailing list. (ffmpeg-devel@ffmpeg.org)\n"
           "[truehd @ 00000000026dae00] [error] No restart header present in substream 0.\n"
           "[truehd @ 00000000026dae00] [error] No samples to output.\n"
           "[info] Input #0, matroska,webm, from 'x.mkv':\n"
           "[info]   Stream #0:0: Video: hevc (Main 10), yuv420p10le(tv), 3840x1608, 23.98 fps (default)\n"
           "[info]   Stream #0:1(eng): Audio: truehd, 48000 Hz, 5.1(side), s32 (24 bit) (default)\n"
           "[info]   Stream #0:2(eng): Audio: eac3 (Dolby Digital Plus + Dolby Atmos), 48000 Hz, 5.1(side), fltp\n"
           "[info]   Stream #0:3: Video: png, rgb24, 533x700 (attached pic)\n"
           "[fatal] At least one output file must be specified\n")

    STREAMS = _json((0, "video", "hevc"), (1, "audio", "truehd"), (2, "audio", "eac3"), (3, "video", "png", 1))

    def _tool(self, pre, streams=None):
        def tool(cmd, *a, **k):
            if _is_stream_list(cmd):
                return 0, streams or self.STREAMS, "", False
            return 1, "", pre, False
        return tool

    def test_left_out_and_said(self):
        with mock.patch.object(checks, "run_tool", self._tool(self.PRE)), \
                mock.patch.object(os.path, "isfile", return_value=True):
            o = checks.open_report(_cfg(), "x.mkv", 0)
        self.assertEqual(o["audio"], [2])
        self.assertIn("audio track 1 (truehd)", o["notes"][0])

    def test_the_samples_decode_only_the_other_tracks(self):
        cfg = _cfg()
        cfg["content"] = {}
        cmds = []

        def tool(cmd, *a, **k):
            if _is_stream_list(cmd):
                return 0, self.STREAMS, "", False
            if "null" not in cmd:
                return 1, "", self.PRE, False
            cmds.append(cmd)
            return 0, "frame=144\n", self.PRE.split("[fatal]")[0], False
        info = {"video_index": 0, "fps": 24.0, "video": ["hevc 3840x1608"], "video_duration": 5862}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            r = checks.deep_check(cfg, "x.mkv", 5862.0, info, True)
        # part of the file wasn't checked: never clean (a clean new copy can let its original be deleted), never
        # damage either
        self.assertEqual(r["status"], "suspect")
        self.assertIn("wasn't checked", r["detail"])
        self.assertIn("this isn't damage", r["detail"])
        self.assertEqual(r["errors"], 0)
        self.assertTrue(all("0:a?" not in c and "0:2" in c and "0:1" not in c for c in cmds))

    def test_when_no_sound_can_be_checked_its_suspect(self):
        cfg = _cfg()
        cfg["content"] = {}
        pre = self.PRE.replace("[info]   Stream #0:2(eng): Audio: eac3 (Dolby Digital Plus + Dolby Atmos), 48000 Hz, "
                               "5.1(side), fltp\n", "")
        cmds = []
        streams = _json((0, "video", "hevc"), (1, "audio", "truehd"), (3, "video", "png", 1))

        def tool(cmd, *a, **k):
            if _is_stream_list(cmd):
                return 0, streams, "", False
            if "null" not in cmd:
                return 1, "", pre, False
            cmds.append(cmd)
            return 0, "frame=144\n", pre.split("[fatal]")[0], False
        info = {"video_index": 0, "fps": 24.0, "video": ["hevc 3840x1608"], "video_duration": 5862}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            r = checks.deep_check(cfg, "x.mkv", 5862.0, info, True)
        self.assertEqual(r["status"], "suspect")
        self.assertIn("wasn't checked", r["detail"])
        self.assertTrue(all("-map" in c and "0:1" not in c and "0:a?" not in c for c in cmds))

    def test_all_tracks_decodable_means_all_checked(self):
        pre = self.PRE.split("[truehd @ 00000000026dae00] [error]")[0].replace("not implemented", "fine")
        pre = pre.replace("upload a sample", "say hello") + "[info] Input #0, matroska,webm, from 'x.mkv':\n"
        with mock.patch.object(checks, "run_tool", self._tool(pre)), \
                mock.patch.object(os.path, "isfile", return_value=True):
            self.assertIsNone(checks.open_report(_cfg(), "x.mkv", 0)["audio"])


class TestFlood(unittest.TestCase):
    def test_a_tool_writing_endless_messages_is_stopped(self):
        code = "import sys\nfor i in range(10**7): sys.stderr.write('[truehd @ 0] No samples to output.\\n')"
        rc, out, err, to = proc.run_tool([sys.executable, "-c", code], 60, low_priority=False, abortable=False,
                                         max_err=1 << 20)
        self.assertTrue(to)
        self.assertLessEqual(len(err), (1 << 20) + 100)
        self.assertTrue(err.endswith(proc.FLOODED + "\n"))

    def test_normal_output_is_unchanged(self):
        rc, out, err, to = proc.run_tool([sys.executable, "-c", "import sys; sys.stderr.write('a\\nb\\n')"], 60,
                                         low_priority=False, abortable=False, max_err=1 << 20)
        self.assertEqual((rc, err.replace("\r", ""), to), (0, "a\nb\n", False))


class TestNoRecordedLength(unittest.TestCase):
    def _probe(self, packets):
        cfg = _cfg()
        out = json.dumps({"format": {"format_name": "matroska,webm", "size": "554068213"},
                          "streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc", "width": 1920,
                                       "height": 1080, "avg_frame_rate": "24/1"},
                                      {"index": 1, "codec_type": "audio", "codec_name": "eac3", "channels": 6}]})

        def tool(cmd, *a, **k):
            if "packet=pts_time,pos" in cmd:
                return 0, packets, "", False
            return 0, out, "", False
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(checks, "readable", return_value=None), \
                mock.patch.object(checks, "zero_blocks_sampled", return_value={"zero": 0, "sampled": 16}):
            return checks.probe(cfg, "x.mkv")

    def test_its_data_runs_to_the_end_suspect_not_corrupt(self):
        r = self._probe("1434.582,553800000\n1434.624,553865621\n")
        self.assertEqual(r["status"], "suspect")
        self.assertAlmostEqual(r["duration"], 1434.624)
        self.assertIn("doesn't record its length", r["detail"])

    def test_the_end_couldnt_be_found_suspect(self):
        r = self._probe("8.0,1000000\n")                 # the read didn't get near the end of the file
        self.assertEqual(r["status"], "suspect")
        self.assertIn("couldn't be found", r["detail"])
        r = self._probe("1300.0,500000000\n")            # its data stops well before the end of the file
        self.assertEqual(r["status"], "suspect")

    def test_a_failed_read_of_the_end_is_try_again_never_corrupt(self):
        cfg = _cfg()
        out = json.dumps({"format": {"format_name": "matroska,webm", "size": "554068213"},
                          "streams": [{"index": 0, "codec_type": "video", "codec_name": "hevc", "width": 1920,
                                       "height": 1080}, {"index": 1, "codec_type": "audio", "codec_name": "eac3"}]})
        for tail in ((0, "", "", True), (1, "", "Invalid data found when processing input", False)):
            def tool(cmd, *a, **k):
                return tail if "packet=pts_time,pos" in cmd else (0, out, "", False)
            with mock.patch.object(checks, "run_tool", tool), mock.patch.object(checks, "readable", return_value=None), \
                    mock.patch.object(checks, "zero_blocks_sampled", return_value={"zero": 0, "sampled": 16}):
                self.assertEqual(checks.probe(cfg, "x.mkv")["status"], "error")

    def test_time_and_position_from_the_same_packets(self):
        # the last packet by position is at the end; an earlier packet has a larger (bogus) time
        r = self._probe("99999.0,1000\n1434.6,553865621\n")
        self.assertAlmostEqual(r["duration"], 1434.6)


class TestConfirmation(unittest.TestCase):
    def test_what_was_said_while_opening_doesnt_confirm_anything(self):
        cfg = _cfg()
        pre = MP3_START + COVER_AND_SUBS + OPENED + "[fatal] At least one output file must be specified\n"
        plain = (MP3_START + COVER_AND_SUBS).replace("[error] ", "")

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", pre, False
            return 0, "", plain, False
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            self.assertEqual(checks.confirm_errors(cfg, "x.mkv", 1350.0, 0, info={"video": ["h264 1920x1080"]}), 0)

    def test_missing_setup_is_decoded_again_and_damage_counts(self):
        cfg = _cfg()
        cmds = []

        def tool(cmd, *a, **k):
            if cmd[0] == "ffprobe":
                return 0, "0\n" if "format=start_time" in cmd else "", "", False
            if "null" not in cmd:
                return 1, "", OPENED, False
            cmds.append(cmd)
            if "concat" in cmd:                      # (damaged everywhere: the longer, the more errors)
                with open(cmd[cmd.index("-i") + 1], encoding="utf-8") as f:
                    lo, hi = (float(ln.split()[1]) for ln in f.read().splitlines()[-2:])
                return 0, "", TestDamageStillCounts.HEVC.replace("[error] ", "") * int((hi - lo) // 6), False
            return 0, "", "[hevc @ 0000000002b801c0] PPS id out of range: 0\n" * 40, False
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            n = checks.confirm_errors(cfg, "x.mp4", 1800.0, 0, info={"video": ["hevc 3840x2160"]})
        self.assertEqual(n, 4 * 3)
        self.assertEqual(["concat" in c for c in cmds], [False, True] * (len(cmds) // 2))

    def test_sound_errors_alone_dont_confirm(self):
        cfg = _cfg()
        aac = TestDamageStillCounts.AAC.replace("[error] ", "") * 5

        def tool(cmd, *a, **k):
            return (1, "", OPENED, False) if "null" not in cmd else (0, "", aac, False)
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            self.assertEqual(checks.confirm_errors(cfg, "x.mkv", 1350.0, 0, info={"video": ["h264 1920x1080"]}), 0)


class TestAttribution(unittest.TestCase):
    """Which stream a message is about comes from the file's own stream list when ffmpeg doesn't say."""
    PRE = ("[info] Input #0, matroska,webm, from 'x.mkv':\n"
           "[info]   Stream #0:0: Video: h264 (High), yuv420p, 1920x1080, 23.98 fps (default)\n"
           "[info]   Stream #0:1: Audio: musepack8 (mpc8), 44100 Hz, stereo, s16p\n"
           "[info]   Stream #0:2: Video: mjpeg (Baseline), yuvj420p, 600x800 (attached pic)\n"
           "[fatal] At least one output file must be specified\n")

    STREAMS = _json((0, "video", "h264"), (1, "audio", "musepack8"), (2, "video", "mjpeg", 1))

    def _streams(self):
        def tool(cmd, *a, **k):
            return (0, self.STREAMS, "", False) if _is_stream_list(cmd) else (1, "", self.PRE, False)
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            return checks.open_report(_cfg(), "x.mkv", 0)["streams"]

    def test_an_audio_decoder_missing_from_the_built_in_list(self):
        cfg = _cfg()
        cfg["thresholds"]["audio_errors_forgiven_per_segment"] = 0
        t = checks.tally("[mpc8 @ 0000000002a00000] [error] Packet size is too big\n" * 3, cfg, "h264", self._streams())
        self.assertEqual((len(t["video"]), len(t["audio"])), (0, 3))

    def test_older_ffmpeg_lines_about_an_audio_stream_are_audio(self):
        cfg = _cfg()
        cfg["thresholds"]["audio_errors_forgiven_per_segment"] = 0
        err = "[error] Error while decoding stream #0:1: Invalid data found when processing input\n" * 4
        t = checks.tally(err, cfg, "h264", self._streams())
        self.assertEqual((len(t["video"]), len(t["audio"])), (0, 4))
        # ... and about the picture, picture
        t = checks.tally(err.replace("#0:1", "#0:0"), cfg, "h264", self._streams())
        self.assertEqual((len(t["video"]), len(t["audio"])), (4, 0))

    def test_cover_art_found_by_the_listing(self):
        self.assertEqual(checks.count_errors("[mjpeg @ 0] [error] bits 252 is invalid\n", _cfg(), "h264",
                                             self._streams()), [])

    def test_an_echo_counts_once_only_right_after_its_reason(self):
        cfg = _cfg()
        cfg["thresholds"]["audio_errors_forgiven_per_segment"] = 0
        # an ignored reason long before doesn't swallow a later failure that came with no reason
        err = ("[hevc @ 0000000002a1c640] [error] PPS changed between slices.\n"
               "[h264 @ 0000000002a00000] [error] something else entirely\n"
               "[vist#0:0/hevc @ 0000000002a00000] [dec:hevc @ 0000000002a10000] [error] Error submitting packet to "
               "decoder: Invalid data found when processing input\n")
        self.assertEqual(len(checks.count_errors(err, cfg)), 2)


class TestFloodedSamples(unittest.TestCase):
    def test_a_sample_stopped_for_endless_messages_is_never_clean(self):
        cfg = _cfg()
        cfg["content"] = {}
        flood = "[hevc @ 0000000002a1c640] [error] PPS changed between slices.\n" * 50 + proc.FLOODED + "\n"

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", OPENED, False
            return 1, "frame=144\n", OPENED + flood, True
        info = {"video_index": 0, "fps": 24.0, "video": ["hevc 1920x1080"], "video_duration": 1350}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            r = checks.deep_check(cfg, "x.mkv", 1350.0, info, True)
        self.assertEqual(r["status"], "suspect")
        self.assertIn("kept reporting errors", r["detail"])


class TestJumpsInByteStreamContainers(unittest.TestCase):
    """MP3 in AVI: after a jump the decoder needs a few packets to find the next frame (measured over 60 jumps
    into a real file: 1 message 41 times, 2-5 sixteen times, 7 three times; another file reached 10 once; none
    in a full decode). Such a sample's sound is decoded again from a few seconds earlier: a hiccup from the jump
    doesn't come back, a message that's really in the file does."""
    BURST = ("[mp3float @ 0000000002997400] [error] Header missing\n"
             "[aist#0:1/mp3 @ 000000000268a680] [dec:mp3float @ 00000000029af0c0] [error] Error submitting packet "
             "to decoder: Invalid data found when processing input\n") * 7
    ONE = BURST[:BURST.index("[aist")] + "\n"

    STREAMS = _json((0, "video", "mpeg4"), (1, "audio", "mp3"))
    DONE = "out_time_us=1400000000\nprogress=end\n"          # decoded the whole span (from the start)

    def _deep(self, container, err, at_start="", again=None, streams=None, duration=1350.0):
        cfg = _cfg()
        cfg["content"] = {}
        self.agains = 0

        def tool(cmd, *a, **k):
            if _is_stream_list(cmd):
                return 0, streams or self.STREAMS, "", False
            if "null" not in cmd:
                return 1, "", OPENED, False
            if "0:0" not in cmd:                                # the sound alone, from a few seconds earlier
                self.agains += 1
                if callable(again):
                    return again()
                return 0, self.DONE, OPENED + (self.ONE if again is None else again), False
            jumped = "-ss" in cmd and float(cmd[cmd.index("-ss") + 1]) > 0
            return 0, "frame=144\n", OPENED + (err if jumped else at_start), False
        info = {"video_index": 0, "fps": 24.0, "video": ["mpeg4 640x480"], "video_duration": duration,
                "container": container}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True), \
                mock.patch.object(checks, "readable", return_value=None), \
                mock.patch.object(os.path, "getsize", return_value=230 << 20):
            return checks.deep_check(cfg, "x.avi", duration, info, True)

    def test_the_resync_after_a_jump_isnt_counted(self):
        self.assertEqual(self._deep("avi", self.BURST)["status"], "ok")
        self.assertEqual(self.agains, 11)

    def test_frame_based_containers_arent_retested(self):
        self.assertEqual(self._deep("matroska,webm", self.BURST)["status"], "suspect")
        self.assertEqual(self.agains, 0)

    def test_messages_that_come_back_still_count(self):
        # damage later in the sample: the second decode, jumping in elsewhere, reports it too
        r = self._deep("avi", self.BURST, again=self.BURST)
        self.assertEqual(r["status"], "suspect")
        self.assertIn("audio decode errors", r["detail"])

    def test_no_retest_without_a_jump(self):
        # a short file decoded whole from the start isn't a jump: "Header missing" there is evidence (7 - 2 = 5)
        r = self._deep("avi", "", at_start=self.BURST, duration=60.0)
        self.assertEqual(r["status"], "suspect")
        self.assertEqual(self.agains, 0)

    def test_ac3_after_a_jump_fails_without_a_reason(self):
        echo = ("[aist#0:1/ac3 @ 000000000282a200] [dec:ac3 @ 0000000002bbeb80] [error] Error submitting packet to "
                "decoder: Invalid data found when processing input\n")
        self.assertEqual(self._deep("avi", echo * 5, again=echo)["status"], "ok")

    def test_a_retry_that_fails_takes_nothing_off(self):
        # ffmpeg ends the retry with an error, or stops early: it says nothing, so the sample keeps its count
        end = self.DONE
        for failed in (lambda: (1, end, OPENED + "[error] Invalid data found when processing input\n", False),
                       lambda: (0, "out_time_us=1000000\nprogress=end\n", OPENED, False),
                       lambda: (0, "out_time_us=4598000\nprogress=end\n", OPENED, False),   # stopped early
                       lambda: (0, "out_time_us=1400000000\nprogress=continue\n", OPENED, False),
                       lambda: (0, end, "[mp3float @ 0] [error] Header missing\n", False),     # no opening marker
                       lambda: (0, end, OPENED + "[mp3float @ 0] [error] overread, skip -5 enddists: -2 -2\n" * 3,
                                False),                                                      # other errors
                       lambda: (0, end, "", False)):
            r = self._deep("avi", self.BURST, again=failed)
            self.assertEqual(r["status"], "suspect")

    def test_a_real_message_hidden_by_the_allowance_counts_in_the_retry(self):
        # the retry counts with no allowance: an explicit error in it means nothing is taken off
        again = "[mp3float @ 0] [error] overread, skip -5 enddists: -2 -2\n" + self.ONE
        self.assertEqual(self._deep("avi", self.BURST, again=again)["status"], "suspect")

    def test_the_retry_decodes_from_the_start_or_for_big_files_jumps_back(self):
        cmds = []
        cfg = _cfg()
        with mock.patch.object(checks, "run_tool", lambda cmd, *a, **k: (cmds.append(cmd), (0, self.DONE, OPENED,
                                                                                            False))[1]), \
                mock.patch.object(checks, "readable", return_value=None):
            with mock.patch.object(os.path, "getsize", return_value=230 << 20):
                checks._audio_again(cfg, "x.avi", 600.0, 6.0, [1], None, "mpeg4")
            with mock.patch.object(os.path, "getsize", return_value=40 << 30):
                checks._audio_again(cfg, "x.m2ts", 600.0, 6.0, [1], None, "h264")
        self.assertNotIn("-ss", cmds[0])
        self.assertEqual(cmds[0][cmds[0].index("-t") + 1], "606.00")
        self.assertEqual(cmds[1][cmds[1].index("-ss") + 1], "597.00")

    def test_two_sound_tracks_arent_retested(self):
        streams = _json((0, "video", "mpeg4"), (1, "audio", "mp3"), (2, "audio", "mp3"))
        self.assertEqual(self._deep("avi", self.BURST, streams=streams)["status"], "suspect")
        self.assertEqual(self.agains, 0)

    def test_real_sound_damage_isnt_retested(self):
        # a 64 KB burst of random bytes inside an MPEG file's AC3 track (synthetic damage): the decoder says
        # what's wrong, so it counts as usual
        dmg = ("[ac3 @ 0000000002a30000] [error] exponent -1 is out-of-range\n"
               "[ac3 @ 0000000002a30000] [error] error decoding the audio block\n") * 3
        t = checks.tally(dmg, _cfg(), "mpeg2video", None)
        self.assertEqual((len(t["audio"]), t["resync"]), (4, 0))


class TestRound2(unittest.TestCase):
    def _deep(self, plain_err, primed_err="", plain_frames=144, primed_frames=162, to=False):
        cfg = _cfg()
        cfg["content"] = {}

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", OPENED, False
            if "concat" in cmd:
                with open(cmd[cmd.index("-i") + 1], encoding="utf-8") as fh:
                    one = fh.read().count("inpoint") == 1
                return 0, "frame=12\n" if one else f"frame={primed_frames}\n", OPENED + primed_err, to
            return 0, f"frame={plain_frames}\n", OPENED + plain_err, to
        info = {"video_index": 0, "fps": 24.0, "video": ["hevc 1920x1080"], "video_duration": 1350,
                "container": "matroska,webm"}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            return checks.deep_check(cfg, "x.mkv", 1350.0, info, True)

    def test_a_flood_is_never_dead_evidence(self):
        # an audio decoder flooding before the picture's frames were reported: not "no frames decode" (that
        # would be corrupt without a second decode), just suspect
        flood = "[aac @ 0000000002a00000] [error] Reserved bit set.\n" * 20 + proc.FLOODED + "\n"
        r = self._deep(flood, flood, plain_frames=0, primed_frames=0, to=True)
        self.assertEqual(r["status"], "suspect")
        self.assertNotIn("no frames decode", r["detail"])

    def test_priming_keeps_the_plain_decodes_other_damage(self):
        dmg = TestDamageStillCounts.HEVC * 2 + "[hevc @ 0000000002b801c0] [error] PPS id out of range: 0\n"
        r = self._deep(dmg, "")
        self.assertNotEqual(r["status"], "ok")
        self.assertEqual(r["errors"], 6 * 11)

    def test_priming_keeps_a_flood(self):
        # the plain decode was stopped for endless messages; the primed one ran cleanly: still never clean
        cfg = _cfg()
        cfg["content"] = {}
        flood = "[hevc @ 0000000002b801c0] [error] PPS id out of range: 0\n" * 30 + proc.FLOODED + "\n"

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", OPENED, False
            if "concat" in cmd:
                with open(cmd[cmd.index("-i") + 1], encoding="utf-8") as fh:
                    one = fh.read().count("inpoint") == 1
                return 0, "frame=12\n" if one else "frame=162\n", OPENED, False
            return 1, "frame=144\n", OPENED + flood, True
        info = {"video_index": 0, "fps": 24.0, "video": ["hevc 1920x1080"], "video_duration": 1350,
                "container": "matroska,webm"}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            r = checks.deep_check(cfg, "x.mkv", 1350.0, info, True)
        self.assertEqual(r["status"], "suspect")
        self.assertIn("kept reporting errors", r["detail"])

    def test_a_primed_retry_that_timed_out_leaves_the_plain_evidence(self):
        # the primed decode didn't cover the sample: the plain decode's messages stand. That's a verdict on
        # message counts alone, which a second CPU decode must confirm before anything moves.
        flood = "[hevc @ 0000000002b801c0] [error] PPS id out of range: 0\n" * 30 + proc.FLOODED + "\n"
        r = self._deep(flood, "", to=True)
        self.assertEqual((r["status"], r.get("basis")), ("corrupt", "errors"))

    def test_a_title_that_mentions_setup_doesnt_trigger_priming(self):
        cfg = _cfg()
        err = OPENED.replace("x.mkv", "PPS id out of range 0.mkv") + "[info]   title : VPS 0 does not exist\n"
        with mock.patch.object(checks, "run_tool", return_value=(0, "frame=144\n", err, False)):
            r = checks.decode_segment(cfg, "x.mkv", 600, 6, 0, hw=False, vcodec="hevc")
        self.assertFalse(r["setup_missing"])

    def test_without_the_listing_unplaced_messages_never_make_corrupt(self):
        cfg = _cfg()
        view = checks.stream_view(None, "h264", "avi")
        legacy = "[error] Error while decoding stream #0:1: Invalid data found when processing input\n" * 30
        t = checks.tally(legacy, cfg, "h264", view)
        self.assertEqual(t["video"], [])
        # ... while the picture's and the container's own messages still count
        t = checks.tally("[h264 @ 0] [error] error while decoding MB 1 2\n[avi @ 0] [error] Something odd\n",
                         cfg, "h264", view)
        self.assertEqual(len(t["video"]), 2)

    def test_confirmation_without_the_listing(self):
        cfg = _cfg()
        legacy = "Error while decoding stream #0:1: Invalid data found when processing input\n" * 20

        def tool(cmd, *a, **k):
            return (1, "", "", True) if "null" not in cmd else (0, "", legacy, False)     # the listing timed out
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            self.assertEqual(checks.confirm_errors(cfg, "x.avi", 1350.0, 0,
                                                   info={"video": ["mpeg4 640x480"], "container": "avi"}), 0)

    def test_no_recorded_length_and_reset_timestamps_isnt_corrupt(self):
        r = TestNoRecordedLength()._probe("3.0,553865621\n")
        self.assertEqual(r["status"], "suspect")


class TestRound3(unittest.TestCase):
    def test_metadata_cant_forge_a_stream(self):
        # a track title with a Unicode line separator and a language with a newline, each followed by text
        # shaped like a stream row: ffmpeg prints those raw in its listing, which is why it isn't parsed
        pre = ("[info] Input #0, matroska,webm, from 'x.mkv':\n"
               "[info]   Stream #0:0(x\n[info]   Stream #0:0: Subtitle: h264\n): Video: h264 (High), yuv420p\n"
               "[info]     Metadata:\n"
               "[info]       title           : Nice\u2028    Stream #0:0: Subtitle: h264\u2028"
               "    Stream #0:9: Subtitle: h264\n"
               "[info]   Stream #0:1: Audio: aac (LC), 48000 Hz, stereo, fltp\n"
               "[fatal] At least one output file must be specified\n")
        streams = _json((0, "video", "h264"), (1, "audio", "aac"))

        def tool(cmd, *a, **k):
            return (0, streams, "", False) if _is_stream_list(cmd) else (1, "", pre, False)
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            o = checks.open_report(_cfg(), "x.mkv", 0)
        self.assertEqual(o["streams"]["index_kind"], {0: "video", 1: "audio"})
        self.assertEqual(o["streams"]["name_kind"]["h264"], "video")
        view = checks.stream_view(o["streams"], "h264", "matroska,webm")
        self.assertEqual(len(checks.tally(TestDamageStillCounts.H264, _cfg(), "h264", view)["video"]), 4)

    def test_a_stream_list_without_the_video_isnt_used(self):
        for streams in (_json((0, "subtitle", "subrip"), (1, "audio", "aac")),
                        _json((0, "video", "h264"), (0, "audio", "aac")), "not json", ""):
            def tool(cmd, *a, **k):
                return (0, streams, "", False) if _is_stream_list(cmd) else (1, "", OPENED, False)
            with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
                o = checks.open_report(_cfg(), "x.mkv", 0)
            self.assertIsNone(o["streams"])

    def test_lines_split_at_newlines_only(self):
        self.assertEqual(checks.lines_of("a\u2028b\r\nc\x0bd\n"), ["a\u2028b", "c\x0bd", ""])

class TestRound5(unittest.TestCase):
    def test_a_primed_decode_that_stops_early_doesnt_erase_frames(self):
        plain = {"start": 600, "frames": 144, "errors": 3, "video": 3, "audio": 0, "setup_lines": 1,
                 "sample": ["[hevc @ 0] PPS id out of range: 0"], "rc": 0, "timeout": False, "detect": None}
        primed = {"start": 600, "frames": 0, "errors": 0, "video": 0, "audio": 0, "sample": [], "rc": 0,
                  "timeout": False, "detect": None}
        m = checks._merge_primed(plain, primed)
        self.assertEqual((m["frames"], m["video"], m["primed"]), (144, 2, True))

    def test_a_read_error_in_a_primed_decode_is_couldnt_read(self):
        err = OPENED + "[concat @ 0000000002a00000] [error] Impossible to open 'x.mkv'\n" \
                       "[in#0/concat @ 0000000002a10000] [error] Error during demuxing: Input/output error\n"
        with mock.patch.object(checks, "run_tool", return_value=(0, "frame=12\n", err, False)), \
                mock.patch.object(checks, "readable", return_value=None):
            r = checks.decode_segment(_cfg(), "x.mkv", 600, 6, 0, primed=True, primer_frames=12, hw=False)
        self.assertIn("access", r)

    def test_a_primed_sample_isnt_retested_for_jumps(self):
        cfg = _cfg()
        cfg["content"] = {}
        burst = TestJumpsInByteStreamContainers.BURST
        agains = []

        def tool(cmd, *a, **k):
            if _is_stream_list(cmd):
                return 0, TestJumpsInByteStreamContainers.STREAMS, "", False
            if "null" not in cmd:
                return 1, "", OPENED, False
            if "0:0" not in cmd:
                agains.append(cmd)
                return 0, "out_time_us=9000000\nprogress=end\n", OPENED, False
            if "concat" in cmd:
                with open(cmd[cmd.index("-i") + 1], encoding="utf-8") as fh:
                    one = fh.read().count("inpoint") == 1
                return 0, "frame=12\n" if one else "frame=162\n", OPENED + ("" if one else burst), False
            return 0, "frame=144\n", OPENED + "[mpeg4 @ 0] [error] non-existing PPS 0 referenced\n", False
        info = {"video_index": 0, "fps": 24.0, "video": ["mpeg4 640x480"], "video_duration": 1350, "container": "avi"}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True), \
                mock.patch.object(checks, "readable", return_value=None):
            r = checks.deep_check(cfg, "x.avi", 1350.0, info, True)
        self.assertEqual(agains, [])
        self.assertEqual(r["status"], "suspect")


class TestRound6(unittest.TestCase):
    def test_a_sound_retry_that_stops_before_the_sample_takes_nothing_off(self):
        # from the start of the file, the sample at 600-606 s: 545 s is 90% of the way, but not into the sample
        j = TestJumpsInByteStreamContainers()
        j.DONE = "out_time_us=545400000\nprogress=end\n"
        self.assertEqual(j._deep("avi", j.BURST)["status"], "suspect")

    def test_a_primed_retry_that_didnt_cover_the_sample_leaves_the_plain_decode(self):
        r, _ = TestMissingSetup()._deep_frames(primed_frames=16)       # 4 frames past the primer: not covered
        self.assertEqual(r["status"], "corrupt")


class TestRound9(unittest.TestCase):
    def _deep(self, sample_err, primed_to=False, plain_frames=144):
        cfg = _cfg()
        cfg["content"] = {}

        def tool(cmd, *a, **k):
            if _is_stream_list(cmd):
                return 0, _json((0, "video", "h264"), (1, "audio", "aac")), "", False
            if "null" not in cmd:
                return 1, "", MP3_START + OPENED, False                 # opening without a jump
            if "concat" in cmd:
                with open(cmd[cmd.index("-i") + 1], encoding="utf-8") as fh:
                    one = fh.read().count("inpoint") == 1
                return 0, "frame=12\n" if one else "frame=3\n", MP3_START * 2 + OPENED, primed_to and not one
            return 0, f"frame={plain_frames}\n", sample_err, False
        info = {"video_index": 0, "fps": 24.0, "video": ["h264 1920x1080"], "video_duration": 1350,
                "container": "matroska,webm"}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            return checks.deep_check(cfg, "x.mkv", 1350.0, info, True)

    def test_damage_met_while_jumping_in_counts(self):
        # each sample reopens the file (the same opening messages, left out) and meets damage while seeking,
        # before ffmpeg's listing
        ebml = "[matroska,webm @ 0000000002584800] [error] 0x00 at pos 2147 (0x863) invalid as first byte of an " \
               "EBML number\n"
        r = self._deep(MP3_START + ebml + OPENED)
        self.assertEqual(r["status"], "suspect")
        self.assertEqual(r["errors"], 11 + 2)        # 11 samples x 1, plus the opening's 4 once less the allowance

    def test_the_opening_alone_isnt_counted_per_sample(self):
        self.assertEqual(self._deep(MP3_START + OPENED)["errors"], 2)

    def test_a_primed_retry_that_times_out_leaves_a_timeout(self):
        # nothing decoded plain, and the primed retry timed out: "decode timed out" (suspect), as before this work
        r = self._deep(MP3_START + OPENED, primed_to=True, plain_frames=0)
        self.assertEqual(r["status"], "suspect")
        self.assertIn("decode timed out", r["detail"])
        self.assertNotIn("no frames decode", r["detail"])


class TestRound10(unittest.TestCase):
    def test_without_the_jump_free_opening_every_sample_counts_all_it_said(self):
        cfg = _cfg()
        cfg["content"] = {}
        ebml = "[matroska,webm @ 0000000002584800] [error] 0x00 at pos 2147 (0x863) invalid as first byte of an " \
               "EBML number\n"
        warn = "[matroska,webm @ 0000000002584800] [warning] a much longer warning " + "x" * 300 + "\n"
        n = [0]

        def tool(cmd, *a, **k):
            if "null" not in cmd:
                return 1, "", "", True                           # the jump-free opening timed out
            n[0] += 1
            return 0, "frame=144\n", (ebml if n[0] % 2 else warn) + OPENED, False
        info = {"video_index": 0, "fps": 24.0, "video": ["h264 1920x1080"], "video_duration": 1350,
                "container": "matroska,webm"}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            r = checks.deep_check(cfg, "x.mkv", 1350.0, info, True)
        self.assertEqual((r["status"], r["errors"]), ("suspect", 6))     # 6 of the 11 samples met the damage


class TestRound12(unittest.TestCase):
    def test_a_short_file_decoded_whole_gets_one_allowance(self):
        # three damaged AAC packets in a 13 s clip: the opening sees one, the decode the rest (old code: 9 = suspect)
        cfg = _cfg()
        cfg["content"] = {}
        aac = "[aac @ 0000000002790fc0] [error] invalid band type\n"
        pre = aac * 2 + OPENED + "[fatal] At least one output file must be specified\n"

        def tool(cmd, *a, **k):
            if _is_stream_list(cmd):
                return 0, _json((0, "video", "h264"), (1, "audio", "aac")), "", False
            if "null" not in cmd:
                return 1, "", pre, False
            return 0, "frame=312\n", aac * 2 + OPENED + aac * 5, False
        info = {"video_index": 0, "fps": 24.0, "video": ["h264 1280x720"], "video_duration": 13,
                "container": "matroska,webm"}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(os.path, "isfile", return_value=True):
            r = checks.deep_check(cfg, "x.mkv", 13.0, info, True)
        self.assertEqual((r["status"], r["errors"]), ("suspect", 7 - 2))

    def test_no_listing_means_the_opening_failed(self):
        with mock.patch.object(checks, "run_tool", return_value=(1, "", "[error] something went wrong\n", False)), \
                mock.patch.object(os.path, "isfile", return_value=True):
            self.assertFalse(checks.open_report(_cfg(), "x.mkv", 0)["ok"])


class TestRepairV6(unittest.TestCase):
    def test_results_counted_the_old_way_are_checked_again(self):
        db = os.path.join(tempfile.mkdtemp(prefix="fm-db6-"), "library.db")
        con = store.connect(db)
        rows = [("cover.mkv", "ok", "corrupt", "23 decode errors e.g. [png @ 0] Invalid PNG signature 0xFFD8FF."),
                ("runaway.mkv", "ok", "suspect", "decode timed out at 30.1min; decode timed out at 60.2min"),
                ("real.mkv", "ok", "corrupt", "no frames decode at 3.0min"),
                ("short.mkv", "corrupt", None, None)]
        for k, ps, ds, dd in rows:
            con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, probe_detail, deep_status, "
                        "deep_detail, verdict) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (k, k, "r", 1, 1, ps, "duration missing or too short (0.0s)" if k == "short.mkv" else "",
                         ds, dd, "corrupt" if "corrupt" in (ps, ds) else "suspect"))
        con.execute("INSERT INTO files(pkey, path, root, size, mtime, probe_status, probe_detail, verdict) "
                    "VALUES('tiny.mkv', 'tiny.mkv', 'r', 1, 1, 'corrupt', 'duration missing or too short (3.2s)', "
                    "'corrupt')")
        con.execute("INSERT INTO actions(pkey, path, status, stage, new_path, created, updated) "
                    "VALUES('old.mkv', 'old.mkv', 'needs_attention', 'searched', 'cover.mkv', 0, 0)")
        con.execute("PRAGMA user_version=5")
        con.commit()
        con.close()
        con = store.connect(db)
        self.assertGreaterEqual(con.execute("PRAGMA user_version").fetchone()[0], 6)     # and any later repairs
        v = dict(con.execute("SELECT pkey, verdict FROM files").fetchall())
        self.assertEqual(v, {"cover.mkv": "pending", "runaway.mkv": "pending", "real.mkv": "corrupt",
                             "short.mkv": None, "tiny.mkv": "corrupt"})
        self.assertEqual(con.execute("SELECT status FROM actions").fetchone()[0], "needs_attention")
        con.close()


class TestH264AfterAJump(unittest.TestCase):
    MMCO = "[h264 @ 0000000002a6e980] [error] mmco: unref short failure\n"

    def test_forgiven_twice_in_a_sample_that_jumped(self):
        cfg = _cfg()
        self.assertEqual(checks.tally(self.MMCO * 2, cfg, "h264", None, jumped=True)["kept"], [])
        # one more counts, but some good files say it many times after a jump: it's never proof of damage
        t = checks.tally(self.MMCO * 3 + "[h264 @ 0] [error] error while decoding MB 1 1\n", cfg, "h264", None, jumped=True)
        self.assertEqual((len(t["kept"]), len(t["video"])), (2, 1))

    def test_many_of_them_make_a_file_suspect_at_most(self):
        opened = {"ok": True, "err": "", "audio": None, "notes": [], "streams": None}
        info = {"video_index": 0, "fps": 24.0, "video": ["h264 1280x720"], "audio": ["aac 2ch"], "container": "matroska"}
        with mock.patch.object(checks, "open_report", return_value=opened), \
                mock.patch.object(checks, "run_tool", return_value=(0, "frame=144\n", OPENED + self.MMCO * 12, False)):
            r = checks.deep_check(_cfg(), "x.mkv", 3600.0, info, True)
        self.assertEqual(r["status"], "suspect", r)
        self.assertIn(" decode errors e.g. [h264", r["detail"])
        self.assertNotIn("audio", r["detail"])

    def test_counted_without_a_jump(self):
        # decoded from the start of the file it means pictures are missing (seven of them in a damaged clip)
        self.assertEqual(len(checks.tally(self.MMCO * 7, _cfg(), "h264", None)["video"]), 7)
        with mock.patch.object(checks, "run_tool", return_value=(0, "frame=144\n", OPENED + self.MMCO * 7, False)):
            r = checks.decode_segment(_cfg(), "x.mkv", 0, 65, 0, hw=False, vcodec="h264")
        self.assertEqual(r["video"], 7)

    def test_not_a_built_in_ignore(self):
        self.assertNotIn("mmco: unref short failure", settings.DEFAULT_IGNORE_PATTERNS)


if __name__ == "__main__":
    unittest.main()

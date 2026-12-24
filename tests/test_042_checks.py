"""0.4.2: zeros that belong to a file's layout aren't damage, smaller gaps and missing endings are found, damage is
confirmed where it was found, and a checksum that couldn't be read isn't passed over in silence."""
import itertools
import json
import os
import random
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, engine, layout, reports, settings, store  # noqa: E402
from framemedic.util import key_of, now  # noqa: E402
from test_replace_rules import _Rules  # noqa: E402

KB, MB = 1 << 10, 1 << 20
OK = {"status": "ok", "detail": "", "errors": 0}
MKV, MP4, TS = "matroska,webm", "mov,mp4,m4a,3gp,3g2,mj2", "mpegts"
INFO = {"video_index": 0, "fps": 24.0, "video": ["h264 1280x720"], "audio": ["aac 2ch"], "container": "matroska,webm"}


def media(n, seed=1):
    return random.Random(seed).randbytes(n).replace(b"\0", b"\1")


def el(ident: str, body: bytes, unknown=False) -> bytes:
    """A Matroska element (its size in 8 bytes, as muxers write big ones)."""
    size = b"\x01" + (b"\xff" * 7 if unknown else len(body).to_bytes(7, "big"))
    return bytes.fromhex(ident) + size + body


def mkv(*parts, unknown=False) -> bytes:
    return el("1A45DFA3", b"\x42\x82\x88matroska") + el("18538067", b"".join(parts), unknown)


def riff(kind: bytes, body: bytes) -> bytes:
    return kind + struct.pack("<I", len(body)) + body + b"\0" * (len(body) % 2)


def avi(*chunks) -> bytes:
    return riff(b"RIFF", b"AVI " + riff(b"LIST", b"hdrl" + media(2000)) + b"".join(chunks))


def cluster(body):
    return el("1F43B675", body)


def void(n):
    return el("EC", bytes(n))


def box(kind: bytes, body: bytes, large=False) -> bytes:
    if large:
        return struct.pack(">I4sQ", 1, kind, len(body) + 16) + body
    return struct.pack(">I4s", len(body) + 8, kind) + body


FTYP = box(b"ftyp", b"isom\0\0\2\0isomiso2")


def fragments(n: int, gone=()) -> bytes:
    """An MP4 made of fragments of 300 KB, with zero bytes in place of the ones in `gone`."""
    parts = [box(b"moof", media(2000, i)) + box(b"mdat", media(300 * KB, i + 1)) for i in range(n)]
    return FTYP + box(b"moov", media(3000)) + b"".join(bytes(len(p)) if i in gone else p for i, p in enumerate(parts))


class _Files(unittest.TestCase):
    def setUp(self):
        self.cfg = engine.Context(settings.load()).cfg
        self.dir = tempfile.mkdtemp()

    def write(self, data, name="film.mkv"):
        p = os.path.join(self.dir, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def read(self, data, info=None, name="film.mkv", broken=True):
        """broken: what decoding the picture where the zeros are would show."""
        with mock.patch.object(checks, "picture_broken_at", return_value=broken) as self.looked:
            return checks.full_read(self.cfg, self.write(data, name), 1200.0, info or INFO)


class TestZerosInTheWholeFile(_Files):
    def test_room_a_program_left_free_is_not_damage(self):
        good = {"a mkv void": mkv(void(5 * MB + 500), cluster(media(MB)), cluster(media(MB, 2))),
                "a void at the end": mkv(cluster(media(MB)), void(3 * MB)),
                "a mp4 free box": FTYP + box(b"free", bytes(5 * MB)) + box(b"mdat", media(MB)),
                "a mp4 skip box": FTYP + box(b"moov", media(5000)) + box(b"mdat", media(MB)) +
                box(b"skip", bytes(3 * MB)),
                "room behind a mkv's end": mkv(cluster(media(MB)), cluster(media(MB, 2))) + bytes(3 * MB + 700),
                "room behind a mp4's end": FTYP + box(b"mdat", media(MB)) + box(b"moov", media(5000)) + bytes(3 * MB),
                "tables of zeros in the header": FTYP + box(b"moov", box(b"sdtp", bytes(300 * KB))) +
                box(b"mdat", media(MB), large=True),
                "an avi junk chunk": avi(riff(b"JUNK", bytes(3 * MB)), riff(b"LIST", b"movi" + media(MB)))}
        for what, data in good.items():
            with self.subTest(what):
                r = self.read(data)
                self.assertEqual((r["status"], r["detail"]), ("ok", ""))
                self.assertEqual(checks.zero_blocks_sampled(self.write(data))["zero"], 0)

    def test_missing_data_is_still_found(self):
        hole = media(MB) + bytes(3 * MB) + media(MB, 2)
        bad = {"in a cluster": mkv(void(5 * MB), cluster(hole)),
               "over the start of a cluster": mkv(cluster(media(MB)), bytes(3 * MB), cluster(media(MB))),
               "after a cluster of unknown size": mkv(el("1F43B675", hole, unknown=True), unknown=True),
               "in mdat": FTYP + box(b"free", bytes(MB)) + box(b"mdat", hole),
               "a mp4 that ends before its index": FTYP + box(b"mdat", media(MB)) + bytes(3 * MB),
               "after a fragment (more may have followed)": fragments(4) + bytes(3 * MB),
               "over the start of a fragment": fragments(4)[:-900 * KB] + bytes(3 * MB) + fragments(4)[-100 * KB:],
               "in an avi": avi(riff(b"LIST", b"movi" + hole)),
               "in a file of another kind": b"OggS" + hole}
        for what, data in bad.items():
            with self.subTest(what):
                r = self.read(data)
                self.assertEqual(r["status"], "corrupt", r)
                self.assertIn("3.0 MB of the file are zero bytes", r["detail"])
                self.assertIn("the picture is broken there", r["detail"])
                self.assertGreaterEqual(checks.zero_blocks_sampled(self.write(data))["zero"], 2)

    def test_zeros_where_the_next_part_must_start(self):
        """In a Matroska file that's damage by the format's own rules: nothing has to be decoded to tell."""
        info = {**INFO, "video_duration": 1200.0}
        half = cluster(media(MB)) + bytes(3 * MB)
        for what, data, found in (("its end never written", mkv(void(9 * KB), half), True),
                                  ("a hole over the start of a cluster", mkv(half, cluster(media(MB))), True),
                                  ("room after the file's own end", mkv(cluster(media(MB))) + bytes(3 * MB), False),
                                  ("no length of its own", mkv(half, unknown=True), False),
                                  ("a hole inside a cluster", mkv(cluster(media(MB) + bytes(3 * MB))), False)):
            with self.subTest(what), mock.patch.object(checks, "run_tool", side_effect=FileNotFoundError("no ffprobe")):
                path = self.write(data)
                self.assertIs(checks.picture_broken_at(self.cfg, path, 1200.0, info, [MB]), True if found else None)

    def test_several_holes_where_zeros_can_be_normal(self):
        """One of them over the start of a cluster proves the damage; the others are missing too."""
        info = {**INFO, "video": ["mpeg2video 1920x1080"], "video_duration": 1200.0}
        hole = bytes(1900 * KB)
        path = self.write(mkv(cluster(media(MB) + hole + media(MB)), cluster(media(MB)), hole, cluster(media(MB))))
        with mock.patch.object(checks, "run_tool", side_effect=FileNotFoundError("no ffprobe")):
            r = checks.full_read(self.cfg, path, 1200.0, info)
        self.assertEqual(r["status"], "corrupt", r)
        self.assertIn("3.7 MB of the file are zero bytes (in 2 places", r["detail"])
        self.assertIn("at one of them or more", r["detail"])

    def test_one_hole_beside_a_dark_scene(self):
        """The codec's own zeros aren't counted as missing."""
        info = {**INFO, "video": ["mpeg2video 1920x1080"], "video_duration": 1200.0}
        dark = b"".join(media(300 * KB, i) + bytes(200 * KB) for i in range(8))
        path = self.write(mkv(cluster(dark + media(MB)), bytes(1100 * KB), cluster(media(MB))))
        with mock.patch.object(checks, "run_tool", side_effect=FileNotFoundError("no ffprobe")):
            r = checks.full_read(self.cfg, path, 1200.0, info)
        self.assertEqual(r["status"], "suspect", r)
        self.assertIn("1.1 MB of the file are zero bytes (near", r["detail"])

    def test_zeros_never_belong_in_a_broadcast_format(self):
        """Every packet of a .ts and every pack of an .mpg starts with a mark of its own, whatever is in it."""
        for container in ("mpegts", "mpeg"):
            for codec in ("mpeg2video", "vc1", "dnxhd", "h264"):
                info = {**INFO, "video": [codec + " 1920x1080"], "audio": ["pcm_bluray 2ch"], "container": container}
                self.assertEqual(checks.odd_zeros(info), 128 * KB, info)
        data = b"G" + media(3 * MB) + bytes(700 * KB) + media(3 * MB)
        self.assertEqual(self.read(data, info, name="film.ts")["status"], "suspect")

    def test_a_gap_of_one_missing_article_makes_a_file_suspect(self):
        for size in (200 * KB, 700 * KB, 1900 * KB):
            for at in (MB, MB + 12345, 3 * MB + 777):          # wherever it starts
                with self.subTest(size=size, at=at):
                    r = self.read(mkv(cluster(media(at) + bytes(size) + media(3 * MB, 2))))
                    self.assertEqual(r["status"], "suspect", r)
                    self.assertIn("zero bytes", r["detail"])

    def test_missing_data_is_damage_only_where_the_picture_is_broken(self):
        data = mkv(cluster(media(MB) + bytes(3 * MB) + media(MB, 2)))
        r = self.read(data, broken=False)
        self.assertEqual(r["status"], "suspect")
        self.assertIn("the picture plays there", r["detail"])
        self.assertEqual(self.read(data, broken=None)["status"], "suspect")          # (it couldn't be told)

    def test_many_small_gaps_make_a_file_suspect_only(self):
        r = self.read(mkv(cluster(b"".join(media(2 * MB, i) + bytes(700 * KB) for i in range(4)) + media(MB))))
        self.assertEqual(r["status"], "suspect")
        self.assertIn("in 4 places", r["detail"])

    def test_formats_that_fill_black_pictures_with_zeros(self):
        """Constant-bitrate MPEG-2 pads easy pictures; DNxHD stores each at a fixed size."""
        black = mkv(cluster(b"".join(media(20 * KB, i) + bytes(230 * KB) for i in range(60)) + media(50 * MB)))
        for codec in ("mpeg2video", "vc1"):
            for played in (False, None):                             # (None: there are too many to look at)
                r = self.read(black, {**INFO, "video": [codec + " 1920x1080"]}, broken=played)
                self.assertEqual((r["status"], r["detail"]), ("ok", ""), codec)
        most = mkv(cluster(b"".join(media(20 * KB, i) + bytes(700 * KB) for i in range(20))))
        for codec in ("dnxhd", "prores", "rawvideo"):
            for played in (False, None):
                self.assertEqual(self.read(most, {**INFO, "video": [codec + " 1920x1080"]}, broken=played)["status"],
                                 "ok", codec)
        hole = mkv(cluster(media(3 * MB) + bytes(5 * MB) + media(3 * MB)))
        self.assertEqual(self.read(hole, {**INFO, "video": ["mpeg2video 1920x1080"]})["status"], "corrupt")

    def test_a_hole_in_a_format_with_full_size_pictures(self):
        """A black picture there can be all zeros, so only one that's broken says anything."""
        hole = mkv(cluster(media(3 * MB) + bytes(6 * MB) + media(3 * MB)))
        for codec in ("dnxhd", "prores"):
            info = {**INFO, "video": [codec + " 1920x1080"]}
            self.assertEqual(self.read(hole, info)["status"], "corrupt", codec)
            for cant_tell in (False, None):
                self.assertEqual(self.read(hole, info, broken=cant_tell)["status"], "ok", codec)

    def test_the_size_of_a_gap_is_exact(self):
        r = self.read(mkv(cluster(media(MB + 777) + bytes(2 * MB) + media(MB))))
        self.assertEqual(r["status"], "corrupt")
        self.assertIn("2.0 MB of", r["detail"])

    def test_the_longest_gaps_are_looked_at_first(self):
        gaps = [1200 * KB] * 4 + [3 * MB]
        self.read(mkv(cluster(b"".join(media(6 * MB, i) + bytes(n) for i, n in enumerate(gaps)) + media(MB))))
        places = self.looked.call_args[0][4]
        self.assertEqual(len(places), 5)
        self.assertEqual(places[0], max(places))

    def test_it_says_how_many_places_are_broken(self):
        data = mkv(cluster(media(3 * MB) + bytes(3 * MB) + media(3 * MB, 1) + bytes(2 * MB) + media(3 * MB, 2)))
        self.assertIn("broken at one of them or more", self.hurt_at(data, INFO, 0)["detail"])

    def test_it_says_the_picture_plays_only_when_it_looked_everywhere(self):
        r = self.read(mkv(cluster(media(6 * MB) + bytes(700 * KB) + media(6 * MB) + bytes(6 * MB))), broken=False)
        self.assertEqual(r["status"], "suspect")
        self.assertNotIn("plays", r["detail"])

    def test_nothing_plays_where_a_file_ends_in_zeros(self):
        for end in (0, 5000):
            r = self.read(mkv(cluster(media(6 * MB)), unknown=True) + bytes(3 * MB) + media(end), broken=False)
            self.assertEqual((r["status"], "plays there" in r["detail"]), ("suspect", end > 0), r)

    def test_smaller_gaps_where_zeros_are_normal(self):
        """Too short to tell from silence or a black picture by themselves, but the picture shows it."""
        data = b"".join(media(3 * MB, i) + bytes(900 * KB) for i in range(4))
        for info in ({**INFO, "audio": ["pcm_s24le 6ch"], "container": "mov,mp4"},
                     {**INFO, "video": ["mpeg2video 1920x1080"]}, {**INFO, "video": ["dnxhd 1920x1080"]}):
            whole = FTYP + box(b"mdat", data)
            r = self.read(whole, info)
            self.assertEqual(r["status"], "suspect", info)
            self.assertIn("broken", r["detail"])
            self.assertEqual(self.read(whole, info, broken=False)["status"], "ok", info)

    def hurt_at(self, data, info, n, sure=True):
        """What the full read says when only the n-th longest stretch is broken."""
        def look(cfg, path, duration, info, places, broken=None):
            broken.append(places[n])
            return True if sure else None
        with mock.patch.object(checks, "picture_broken_at", look):
            return checks.full_read(self.cfg, self.write(data), 1200.0, info)

    def test_only_the_broken_place_counts_where_zeros_are_normal(self):
        """A small hole among black pictures: its own size and place, not those of all the zeros."""
        data = mkv(cluster(media(3 * MB) + bytes(4 * MB) + media(3 * MB, 1) + bytes(1500 * KB) + media(3 * MB, 2)))
        r = self.hurt_at(data, {**INFO, "video": ["mpeg2video 1920x1080"]}, 1)
        self.assertEqual(r["status"], "suspect", r)
        self.assertIn("1.5 MB of the file are zero bytes (near 10 MB) and the picture is broken there", r["detail"])
        self.assertEqual(self.hurt_at(data, INFO, 1)["status"], "corrupt")              # (here all of it is missing)

    def test_errors_beside_zeros_everywhere_are_never_ok(self):
        data = FTYP + box(b"mdat", b"".join(media(3 * MB, i) + bytes(900 * KB) for i in range(4)))
        r = self.hurt_at(data, {**INFO, "audio": ["pcm_s24le 6ch"], "container": "mov,mp4"}, 0, sure=False)
        self.assertEqual(r["status"], "suspect", r)
        self.assertIn("doesn't decode cleanly there", r["detail"])

    def test_a_few_zeros_are_nothing(self):
        self.assertEqual(self.read(mkv(cluster(media(MB) + bytes(60 * KB) + media(MB))))["status"], "ok")

    def test_silence_in_uncompressed_sound(self):
        data = FTYP + box(b"mdat", b"".join(media(3 * MB, i) + bytes(700 * KB) for i in range(4)))
        pcm = {**INFO, "audio": ["pcm_s24le 6ch"], "container": "mov,mp4,m4a,3gp,3g2,mj2"}
        for played in (False, None):                                 # (None: there are too many to look at)
            self.assertEqual(self.read(data, pcm, broken=played)["status"], "ok")
        self.assertEqual(self.read(data)["status"], "suspect")
        # Matroska keeps sound in small blocks: there it can't be silence; nor when it's a quarter of the file
        self.assertEqual(self.read(mkv(cluster(data)), {**pcm, "container": "matroska,webm"})["status"], "suspect")
        half = FTYP + box(b"mdat", b"".join(media(700 * KB, i) + bytes(700 * KB) for i in range(8)))
        self.assertEqual(self.read(half, pcm, broken=None)["status"], "suspect")
        self.assertEqual(self.read(half, pcm, broken=False)["status"], "ok")
        mixed = FTYP + box(b"mdat", media(MB) + bytes(MB) + b"".join(media(700 * KB, i) + bytes(700 * KB) for i in range(8)))
        self.assertIn("in 9 places", self.read(mixed, pcm, broken=None)["detail"])
        whole = FTYP + box(b"mdat", media(MB) + bytes(5 * MB) + media(MB))
        self.assertEqual(self.read(whole, pcm)["status"], "corrupt")

    def test_a_read_error_says_where_and_is_never_damage(self):
        class Fails:
            def __init__(self, f):
                self.f, self.n = f, 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

            def read(self, n):
                self.n += 1
                if self.n > 2:
                    raise OSError(23, "Data error (cyclic redundancy check)")
                return self.f.read(n)
        path = self.write(media(12 * MB))
        with mock.patch.object(checks, "open", lambda p, *a, **k: Fails(open(p, *a, **k)), create=True):
            r = checks.full_read(self.cfg, path, 1200.0, INFO)
        self.assertEqual(r["status"], "error")
        self.assertNotIn("hash", r)
        self.assertIn("cyclic redundancy check", r["detail"])
        self.assertIn("near 8 MB", r["detail"])


class TestMissingEnding(_Files):
    def quick(self, data, last, name="film.mkv", duration=1200.0):
        path = self.write(data, name)
        out = json.dumps({"format": {"format_name": "matroska,webm", "duration": str(duration), "size": str(len(data))},
                          "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264", "width": 1280,
                                       "height": 720, "avg_frame_rate": "24/1"},
                                      {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2}]})
        with mock.patch.object(checks, "run_tool", return_value=(0, out, "", False)), \
                mock.patch.object(checks, "_last_packets", return_value=last):
            return checks.probe(self.cfg, path)

    def test_a_file_shorter_than_it_says(self):
        whole = {"mkv": mkv(cluster(media(4 * MB)), cluster(media(4 * MB, 2))),
                 "mp4": FTYP + box(b"moov", media(9000)) + box(b"mdat", media(8 * MB))}
        for what, data in whole.items():
            with self.subTest(what):
                self.assertEqual(self.quick(data, None)["status"], "ok")            # (nothing missing: not even asked)
                r = self.quick(data[:-2 * MB], {0: 1170.0, 1: 1171.0})
                self.assertEqual(r["status"], "corrupt", r)
                self.assertIn("2.0 MB", r["detail"])
                self.assertIn("the picture stops about 30 seconds early", r["detail"])
                self.assertEqual(self.quick(data[:-200 * KB], {0: 1190.0, 1: 1190.0})["status"], "suspect")

    def test_only_an_index_missing_is_not_corrupt(self):
        data = mkv(cluster(media(6 * MB)), el("1C53BB6B", media(2 * MB)))
        r = self.quick(data[:-2 * MB], {0: 1199.5, 1: 1199.9})
        self.assertEqual(r["status"], "suspect")

    def test_a_last_subtitle_that_stays_up_longer(self):
        """The file's length is then the subtitle's, not the picture's."""
        path = self.write(mkv(cluster(media(6 * MB)), el("1941A469", media(2 * MB)))[:-2 * MB])
        with mock.patch.object(checks, "_last_packets", return_value={0: 1199.9, 1: 1199.9, 2: 1198.0}):
            own = {**INFO, "video_duration": 1200.0}
            self.assertEqual(checks.cut_short(self.cfg, path, 1206.0, own)["status"], "suspect")
            self.assertEqual(checks.cut_short(self.cfg, path, 1206.0, INFO)["status"], "suspect")
        path = self.write(mkv(cluster(media(6 * MB)))[:-2 * MB])
        with mock.patch.object(checks, "_last_packets", return_value={0: 1196.0, 1: 1199.9}):
            r = checks.cut_short(self.cfg, path, 1206.0, own)
        self.assertEqual(r["status"], "corrupt")
        self.assertIn("about 4 seconds early", r["detail"])

    def test_only_an_attachment_cut_off(self):
        """Picture and sound are whole; without its own length the picture's end can't be compared."""
        path = self.write(mkv(cluster(media(6 * MB)), el("1941A469", media(5 * MB)))[:-4 * MB])
        with mock.patch.object(checks, "_last_packets", return_value={0: 119.9, 1: 119.9, 2: 540.0}):
            self.assertEqual(checks.cut_short(self.cfg, path, 541.0, INFO)["status"], "suspect")

    def test_an_end_that_cant_be_read_is_tried_again(self):
        self.assertEqual(self.quick(mkv(cluster(media(4 * MB)))[:-2 * MB], None)["status"], "error")

    def test_files_that_dont_say_their_size(self):
        for data in (mkv(cluster(media(MB)), unknown=True), FTYP + struct.pack(">I4s", 0, b"mdat") + media(MB),
                     FTYP + box(b"mdat", media(MB)) + media(5000), b"RIFF" + media(MB)):
            self.assertEqual(self.quick(data, {0: 1.0})["status"], "ok")

    def test_the_deep_check_and_the_checksum_see_it_too(self):
        path = self.write(mkv(cluster(media(6 * MB)))[:-2 * MB])
        with mock.patch.object(checks, "_last_packets", return_value={0: 1170.0}):
            self.assertEqual(checks.deep_check(self.cfg, path, 1200.0, dict(INFO), True)["status"], "corrupt")
            self.assertEqual(checks.full_read(self.cfg, path, 1200.0, INFO)["status"], "corrupt")


class TestSampledZeros(_Files):
    def quick(self, zero, broken, codec="h264", tail=0, length="1200"):
        path = self.write(mkv(cluster(media(3 * MB))))
        data = {"format": {"duration": length, "format_name": "matroska,webm"}, "streams": [
            {"codec_type": "video", "codec_name": codec, "index": 0}, {"codec_type": "audio", "codec_name": "ac3"}]}
        with mock.patch.object(checks, "run_tool", return_value=(0, json.dumps(data), "", False)), \
                mock.patch.object(checks, "zero_blocks_sampled",
                                  return_value={"sampled": 16, "zero": zero, "at": list(range(zero)), "tail": tail}), \
                mock.patch.object(checks, "_file_end", return_value=False), \
                mock.patch.object(checks, "picture_broken_at", return_value=broken):
            self.said = checks.probe(self.cfg, path)
            return self.said["status"]

    def test_a_file_whose_end_was_never_written(self):
        """A recording format keeps no length, and with its end empty none can be found: nothing to decode there."""
        self.assertEqual(self.quick(8, None, tail=8, length="N/A"), "corrupt")
        self.assertEqual(self.quick(4, None, tail=4, length="N/A"), "corrupt")
        for zero, tail in ((3, 3), (8, 0)):
            self.assertEqual(self.quick(zero, None, tail=tail, length="N/A"), "suspect")
            self.assertIn("zero bytes", self.said["detail"])

    def test_zeros_up_to_the_end_are_told_from_others(self):
        for data, tail in ((media(4 * MB) + bytes(4 * MB), 8), (bytes(4 * MB) + media(4 * MB), 0),
                           (media(2 * MB) + bytes(MB) + media(3 * MB) + bytes(2 * MB), 4)):
            r = checks.zero_blocks_sampled(self.write(b"G" + data, "film.ts"))
            self.assertIn(r["tail"], (tail, tail + 1), r)

    def test_room_after_the_end_of_a_recording(self):
        """ffmpeg looks for the next packet in it, which isn't damage to the picture."""
        line = "[mpegts @ 000001] max resync size reached, could not find sync byte\n"
        self.assertEqual(checks.tally(line * 50, self.cfg, "h264")["video"], [])

    def test_a_few_only_count_where_the_picture_is_broken(self):
        self.assertEqual(self.quick(2, True), "corrupt")
        self.assertEqual(self.quick(2, False), "suspect")
        for zero in (2, 9, 16):                                          # (it couldn't be told: the deep check looks)
            self.assertEqual(self.quick(zero, None), "suspect")

    def test_formats_with_full_size_pictures(self):
        self.assertEqual(self.quick(5, True, "prores"), "corrupt")
        self.assertEqual(self.quick(5, None, "prores"), "ok")


class TestAListOfOtherFiles(_Files):
    """ffmpeg opens whatever a playlist names, also a web address: a "video" that is one never gets that far."""
    LISTS = {
        "hls": "#EXTM3U\n#EXT-X-TARGETDURATION:20\n#EXTINF:20.0,\nhttp://127.0.0.1:9/a.ts\n#EXT-X-ENDLIST\n",
        "dash": f'<?xml version="1.0"?>\n<!--{"x" * 9000}-->\n<MPD profiles="urn:mpeg:dash:profile:isoff-live:2011">'
                "<Period><BaseURL>http://127.0.0.1:9/a.mp4</BaseURL></Period></MPD>",
        "imf": '<?xml version="1.0"?>\n<CompositionPlaylist><ContentTitle>A</ContentTitle></CompositionPlaylist>',
        "sdp": "v=0\nc=IN IP4 127.0.0.1\nm=video 9 RTP/AVP 96\n",
        "concat": "ffconcat version 1.0\nfile a.mp4\n"}

    def test_no_program_is_started_on_it(self):
        with mock.patch.object(checks, "run_tool", side_effect=AssertionError("started a program")):
            for what, text in self.LISTS.items():
                with self.subTest(what):
                    path = self.write(text.encode(), "film.mp4")
                    for r in (checks.probe(self.cfg, path), checks.deep_check(self.cfg, path, 1200.0, INFO, False)):
                        self.assertEqual(r["status"], "corrupt", r)
                        self.assertIn("not a video", r["detail"])

    def test_one_behind_the_tag_of_a_song(self):
        """ffmpeg skips such a tag (ID3) and goes by what follows."""
        def tag(n, version=4, footer=b""):
            size = bytes(n >> s & 127 for s in (21, 14, 7, 0))
            return b"ID3" + bytes([version, 0, 16 if footer else 0]) + size + bytes(n) + footer
        for before in (tag(20), tag(5000, 3), tag(200_000), tag(20, footer=b"3DI" + bytes(7))):
            for what, text in self.LISTS.items():
                with self.subTest(what, before=len(before)), \
                        mock.patch.object(checks, "run_tool", side_effect=AssertionError("started a program")):
                    self.assertIn("not a video", checks.probe(self.cfg, self.write(before + text.encode()))["detail"])
        # one that's too long for that is judged by its own text
        dash = b'ID3\4\1\x10\x7f\x7f\x7f\x7f<MPD profiles="urn:mpeg:dash:profile:isoff-live:2011">'
        with mock.patch.object(checks, "run_tool", side_effect=AssertionError("started a program")):
            self.assertIn("not a video", checks.probe(self.cfg, self.write(dash + b" " * 9000))["detail"])
        for data in (tag(20) + media(MB), tag(20), tag(20)[:15], b"ID3", tag(2 * MB)[:MB]):
            with mock.patch.object(checks, "run_tool", return_value=(1, "", "Invalid data found", False)) as ran:
                self.assertNotIn("not a video", checks.probe(self.cfg, self.write(data))["detail"])
                self.assertTrue(ran.called)

    def test_a_long_text_takes_no_time(self):
        path, t = self.write(b"<MPD" * 300_000), time.process_time()          # (not the wait for a busy disk)
        self.assertEqual(checks.probe(self.cfg, path)["status"], "corrupt")
        self.assertLess(time.process_time() - t, 5)

    def test_nothing_else_is_taken_for_one(self):
        empty = (bytes([0x47, 0x1F, 0xFF, 0x10]) + b"\xff" * 184) * 40        # (packets that only fill up a recording)
        about = "".join(self.LISTS.values()).encode()
        for what, data in {"a recording that starts with empty packets": empty + media(MB),
                           "a film whose description quotes them": mkv(el("1254C367", about), cluster(media(MB))),
                           "text": b"export const a = 1;\n" * 400, "nothing": b""}.items():
            with self.subTest(what), \
                    mock.patch.object(checks, "run_tool", return_value=(1, "", "Invalid data found", False)) as ran:
                self.assertNotIn("not a video", checks.probe(self.cfg, self.write(data))["detail"])
                self.assertTrue(ran.called)


class TestTheDetailsWindow(unittest.TestCase):
    def test_the_file_details_window_shows_the_whole_file(self):
        from framemedic.gui import page_files
        r = {c: None for c in ("tdarr_note", "probe_detail", "deep_detail", "user_override", "plex_flag", "info", "size",
                               "mtime", "duration", "probe_at", "deep_at", "probe_status", "deep_status", "hash_at",
                               "hash_error", "hash_error_at", "changed_at", "hash_again")}
        r.update(path="film.mkv", pkey="film.mkv", verdict="suspect", hash_status="suspect", hash_detail="a gap")
        page = mock.Mock()
        page.get_con.return_value.execute.return_value.fetchone.return_value = r
        page.get_con.return_value.execute.return_value.fetchall.return_value = []
        with mock.patch.object(page_files, "TextDialog") as shown:
            page_files.FilesPage.show_details(page, r)
        self.assertIn("suspect a gap", shown.call_args[0][2])


class TestConfirmingWhereItWasFound(_Files):
    def deep(self, errors_at, new=True, **kw):
        """A deep check of a file whose picture has 40 errors around one time (or errors_at(start) errors, None: no
        picture)."""
        opened = {"ok": True, "err": "", "audio": None, "notes": [], "streams": None}
        self.asked = []

        def decode(cfg, p, start, length, vidx, **k):
            self.asked.append(start)
            n = errors_at(start) if callable(errors_at) else 40 if start <= errors_at < start + length else 0
            gone, n = n is None, n or 0
            return {"start": start, "frames": 0 if gone else int(24 * length), "errors": n, "video": n, "audio": 0,
                    "resync": 0,
                    "sample": ["[h264] error while decoding MB 1 1"] * min(n, 3), "rc": 0, "timeout": False,
                    "flooded": False, "primed": False, "setup_missing": False, "setup_lines": 0, "open": "",
                    "detect": None}
        with mock.patch.object(checks, "open_report", return_value=opened), \
                mock.patch.object(checks, "_nothing_lost", return_value=False), \
                mock.patch.object(checks, "decode_segment", decode):
            return checks.deep_check(self.cfg, self.write(media(MB)), 3600.0, dict(INFO), new, **kw)

    def test_a_few_errors_here_and_there_never_add_up(self):
        """Each check also looks where the one before met errors. Together those places came to more and more, until
        a file with a few errors in some spots was called corrupt."""
        for each in (4, 8):
            for seed in range(20):
                random.seed(seed)
                at, seen = [], []
                for n in range(30):
                    r = self.deep(lambda start: each if int(start / 60) in (5, 25) else 0, new=n == 0, at=at)
                    at = r["bad_at"]
                    seen.append(r["status"])
                self.assertNotIn("corrupt", seen, (each, seed, seen))
                if each == 8 and "suspect" in seen:         # (enough at one place: once found, it stays found)
                    self.assertNotIn("ok", seen[seen.index("suspect"):], (seed, seen))
                elif each == 4:
                    self.assertLess(seen.count("suspect"), 5, (seed, seen))

    def test_a_place_that_is_broken_by_itself_still_counts(self):
        r = self.deep(1000.5, at=[1000.0, 2000.0])
        self.assertEqual((r["status"], r["basis"]), ("corrupt", "errors"))

    def test_places_without_a_picture_are_kept_before_ones_with_errors(self):
        with mock.patch.object(checks.random, "uniform", lambda a, b: a):
            r = self.deep(lambda start: None if 1000 < start < 1100 else 3)
        self.assertEqual(r["status"], "corrupt", r)
        self.assertTrue(1000 < r["bad_at"][0] < 1100, r)

    def test_the_place_is_kept_and_looked_at_again(self):
        with mock.patch.object(checks.random, "uniform", lambda a, b: a):
            first = self.deep(0.5)
            self.assertEqual((first["status"], first["bad_at"]), ("corrupt", [0.0]))
            self.assertEqual(self.deep(1000.5)["bad_at"], [])
            again = self.deep(1000.5, at=[1000.0])
        self.assertEqual((again["status"], again["bad_at"]), ("corrupt", [1000.0]))

    def test_the_second_decode_looks_there_as_well(self):
        cmds = []

        def tool(cmd, *a, **k):
            if "-ss" not in cmd:
                return 0, "0\n" if "format=start_time" in cmd else "", "", False
            cmds.append(cmd)
            start, length = (float(cmd[cmd.index(x) + 1]) for x in ("-ss", "-t"))
            return 0, "", "[h264 @ 0] error while decoding MB 1 1\n" * 40 * (start <= 1000.5 < start + length), False
        opened = {"ok": True, "err": "", "audio": None, "notes": [], "streams": None}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(checks, "open_report", return_value=opened):
            self.assertEqual(checks.confirm_errors(self.cfg, "x.mkv", 3600.0, 0, info=INFO), 0)
            self.assertEqual(checks.confirm_errors(self.cfg, "x.mkv", 3600.0, 0, info=INFO, at=[1000.0]), 40)
            self.assertEqual(checks.confirm_errors(self.cfg, "x.mkv", 3600.0, 0, info=INFO, at=[2000.0]), 0)
        self.assertTrue(all("repeat+error" in c for c in cmds))     # (a repeated message counts each time)

    def confirmed(self, says, keyframes=10, line="[h264 @ 0] error while decoding MB 1 1", container=MKV, swings=0,
                  video="h264 1280x720", pauses=(), hole=0, **kw):
        """The second count of a film. says(from where it's decoded, the last time shown): how many errors (line), or
        the lines themselves. swings: how many more there are every second time when several threads decode. pauses: the
        recording was interrupted between these times. hole: how many bytes the file lacks at each of them."""
        turn = itertools.count()

        def tool(cmd, *a, **k):
            if "-read_intervals" in cmd:
                at, end = cmd[cmd.index("-read_intervals") + 1].split("%")
                at = float(at) // keyframes * keyframes
                listed = [t for t in (at + n / 2 for n in range(4000)) if not any(a < t < b for a, b in pauses)]
                listed = listed[:int(end[2:])] if end.startswith("+#") else [t for t in listed if t <= float(end)]
                place = [int(1800 * t + sum(hole - 1800 * (b - a) for a, b in pauses if b <= t)) for t in listed]
                return 0, "".join(f"0,{t},{t},900,{at},{'__' if t % keyframes else 'K_'}\n"
                                  for t, at in zip(listed, place)), "", False
            if "-ss" not in cmd:
                return 0, "0\n" if "format=start_time" in cmd else "", "", False
            start, length = (float(cmd[cmd.index(x) + 1]) for x in ("-ss", "-t"))
            said = says(start // keyframes * keyframes, start + length)
            if isinstance(said, int):
                said = [line] * (said + swings * (said > 0 and cmd[cmd.index("-threads") + 1] != "1" and next(turn) % 2))
            return 0, "", "".join(x + "\n" for x in said), False
        opened = {"ok": True, "err": "", "audio": None, "notes": [], "streams": None}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(checks, "open_report", return_value=opened):
            return checks.confirm_errors(self.cfg, self.write(media(MB)), 3600.0, 0,
                                         info={**INFO, "container": container, "video": [video]}, **kw)

    def test_what_is_only_said_after_a_jump_confirms_nothing(self):
        """Some good files give errors after every jump into them, and none when they're played."""
        self.assertEqual(self.confirmed(lambda begin, end: 9 if begin else 0), 0)
        self.assertEqual(self.confirmed(lambda begin, end: 9 if begin else 0, at=[1003.0, 7.0]), 0)

    def test_chance_confirms_nothing(self):
        """With several threads, how much a decoder says after a jump can differ from one time to the next."""
        self.assertEqual(self.confirmed(lambda begin, end: 9 if begin else 0, at=[1003.0, 7.0], swings=6), 0)

    def test_one_broken_picture_is_too_little(self):
        """An MPEG-2 decoder has something to say about each row of a picture that was cut short, as where two recordings
        were joined: dozens of errors for one picture."""
        def rows(*those):
            return [f"[mpeg2video @ 0] Invalid mb type in I-frame at 0 {row}" for row in those]
        cut = [*rows(29), "[mpeg2video @ 0] slice mismatch", *rows(2, 3, *range(5, 36))]
        enough = self.cfg["thresholds"]["deep_errors_suspect"]

        def count(*places, said=cut, video="mpeg2video 720x576", **kw):
            return self.confirmed(lambda begin, end: [x for t in places if begin <= t < end for x in said], video=video,
                                  container=TS, **kw)
        self.assertLess(count(1004.0, at=[1003.0]), enough)
        self.assertLess(count(1004.0, at=[999.0, 1000.5, 1003.0]), enough)            # (each of them sees the same one)
        self.assertLess(count(1004.0, at=[1003.0, 1030.0, 1057.0], keyframes=100), enough)       # (in a long pause too)
        self.assertLess(count(1004.0, 2004.0, at=[1003.0, 2003.0]), enough)
        # (a broken row can run on into the next one)
        self.assertLess(count(1004.0, at=[1003.0], said=rows(36, 4, 7, 8, 9, 12, 11, 12, 13, 14, 17, 16, 18, *range(19, 36))),
                        enough)
        three = dict(at=[503.0, 1003.0, 2003.0])
        self.assertGreaterEqual(count(504.0, 1004.0, 2004.0, **three), enough)
        # It's no sign of damage at all where the recording was interrupted, unless a part of the file is missing there
        stops = [(t, t + 60) for t in (504.0, 1004.0, 2004.0)]
        self.assertEqual(count(504.0, 1004.0, 2004.0, pauses=stops, **three), 0)
        self.assertEqual(count(504.0, 1004.0, 2004.0, pauses=stops, said=rows(29, 30), **three), 0)
        self.assertGreaterEqual(count(504.0, 1004.0, 2004.0, said=rows(29, 30), **three), enough)
        self.assertGreaterEqual(count(504.0, 1004.0, 2004.0, pauses=stops, hole=MB, **three), enough)
        for t in (0.2, 0.9):                          # (ffmpeg reads on a little: the pause can start after the sample)
            self.assertEqual(count(503.5, 1003.5, 2003.5, pauses=stops, at=[n + 498 - t for n in (0, 500, 1500)]), 0)
        # so short, it can just as well be a lost piece of a download
        short = [(t, t + 3) for t in (504.0, 1004.0, 2004.0)]
        self.assertGreaterEqual(count(504.0, 1004.0, 2004.0, pauses=short, **three), enough)
        self.assertGreaterEqual(count(504.0, 1004.0, 2004.0, pauses=stops, said=cut * 2, **three), enough)
        with mock.patch.object(checks, "_side_by_side", return_value=None):                       # (it couldn't be read)
            self.assertIsNone(count(504.0, 1004.0, 2004.0, pauses=stops, **three))
        self.assertGreaterEqual(count(1004.0, at=[1003.0], said=cut * 2), enough)     # (more than one)
        self.assertGreaterEqual(count(1004.0, at=[1003.0], said=rows(7, 3, 21, 1, 30, 12)), enough)
        self.assertGreaterEqual(count(1004.0, at=[1003.0], said=["[h264 @ 0] error while decoding MB 1 1"] * 5,
                                      video="h264 1920x1080"), enough)

    def test_a_broken_structure_confirms_wherever_its_said(self):
        """With parts of an MKV or a WMV missing, ffmpeg looks for the place it should jump to and comes past the damage
        each time: the same errors before the place and at it."""
        for container, line in (("matroska,webm", "[matroska,webm @ 0] 0x00 at pos 37753660 (0x240133c) invalid as first "
                                                  "byte of an EBML number"),
                                ("asf", "[asf @ 0] ff asf bad header 0  at:26459175")):
            self.assertGreaterEqual(self.confirmed(lambda begin, end: 3 if begin else 0, line=line, container=container,
                                                   at=[1003.0]), 5, line)
        self.assertEqual(self.confirmed(lambda begin, end: 3 if begin else 0, line="[vc1 @ 0] warning: something"), 0)

    def test_damage_right_before_the_place_still_confirms(self):
        """A jump starts at the keyframe before the place: the errors can lie between the two."""
        for damage in (1000.0, 1001.0, 1004.0, 1008.9):
            self.assertGreaterEqual(self.confirmed(lambda begin, end: 9 * (begin > 0) + 8 * (begin <= damage < end),
                                                   at=[1003.0]), 8, damage)

    def test_a_count_that_cant_be_made_confirms_nothing(self):
        def tool(cmd, *a, **k):
            if "-ss" in cmd:
                return 0, "", "[h264 @ 0] error while decoding MB 1 1\n" * 9, False
            return 1, "", "", True
        opened = {"ok": True, "err": "", "audio": None, "notes": [], "streams": None}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(checks, "open_report", return_value=opened):
            self.assertIsNone(checks.confirm_errors(self.cfg, self.write(media(MB)), 3600.0, 0, info=INFO))


def avi_with_index(sizes, gone=(), base="movi", index=True, start=2000, between=b""):
    """An AVI of picture chunks of these sizes, with zero bytes in place of the ones in `gone`. base: what the index
    counts its places from. Returns (the file, where each chunk starts)."""
    body, at, places = b"movi", [], []
    for i, n in enumerate(sizes):
        body += between
        at.append(len(body))
        chunk = riff(b"00dc" if i % 2 == 0 else b"01wb", media(n, i + 1))
        body += bytes(len(chunk)) if i in gone else chunk
    head = 12 + 8 + 4 + start                         # (RIFF, then the header list: see avi)
    first = head + 8
    places = [first + a for a in at]
    idx = b"".join(struct.pack("<4sIII", b"00dc" if i % 2 == 0 else b"01wb", 16, a if base == "movi" else first + a, n)
                   for i, (a, n) in enumerate(zip(at, sizes)))
    return riff(b"RIFF", b"AVI " + riff(b"LIST", b"hdrl" + media(start)) + riff(b"LIST", body) +
                (riff(b"idx1", idx) if index else b"")), places


class TestWhatAnAviSaysItHolds(_Files):
    """An AVI's pictures have no times, so ffmpeg reads past a hole as if nothing was missing there. Its index knows."""
    SIZES = [40_000, 3_000] * 40

    def look(self, data, *places):
        return layout.listed_but_empty(self.write(data, "a.avi"), list(places))

    def test_zeros_in_place_of_what_the_index_lists(self):
        for base in ("movi", "file"):
            data, at = avi_with_index(self.SIZES, gone=range(20, 45), base=base)
            self.assertIs(self.look(data, at[20] + 5000), True, base)
            self.assertIs(self.look(data, at[60] + 10), False, base)              # (the chunks there are all there)
            self.assertIs(self.look(data, at[60] + 10, at[20] + 5000), True, base)

    def test_zeros_inside_one_picture_prove_nothing(self):
        data, at = avi_with_index([3_000, 3_000, 400_000] + self.SIZES)
        data = data[:at[2] + 1000] + bytes(300_000) + data[at[2] + 301_000:]
        self.assertIs(self.look(data, at[2] + 2000), False)

    def test_when_it_cant_be_told(self):
        data, at = avi_with_index(self.SIZES, gone=range(20, 45), index=False)
        self.assertIsNone(self.look(data, at[20] + 5000))
        whole, at = avi_with_index(self.SIZES, gone=range(20, 45))
        n = whole.index(b"idx1") + 8
        for odd in (whole[:n] + bytes(len(whole) - n),                            # (an index of zeros)
                    whole[:n] + whole[n:][::-1],                                  # (nonsense)
                    whole[:n] + whole[n + 160:] + whole[n:n + 160]):              # (not in order)
            self.assertIsNone(self.look(odd, at[20] + 5000))
        self.assertIsNone(self.look(whole, len(whole) + 5))                       # (past everything it lists)
        self.assertIsNone(layout.listed_but_empty(self.write(mkv(cluster(media(5000)))), [100]))
        self.assertIsNone(layout.listed_but_empty(self.write(b"RIFF"), [0]))

    def test_the_checks_go_by_it(self):
        info = {**INFO, "container": "avi", "video": ["mpeg4 640x480"]}
        with mock.patch.object(checks, "_start_time", return_value=0.0), \
                mock.patch.object(checks, "_byte_to_time", return_value=([1.0, 5.0], 8.0)), \
                mock.patch.object(checks, "_gap_at", return_value=0.0), \
                mock.patch.object(checks, "decode_segment", return_value={"frames": 100, "errors": 0, "video": 0,
                                                                          "timeout": False}):
            for gone, index, want in ((range(20, 45), True, True), ((), True, False), (range(20, 45), False, None)):
                data, at = avi_with_index(self.SIZES, gone=gone, index=index)
                p = self.write(data, "a.avi")
                self.assertIs(checks.picture_broken_at(self.cfg, p, 100.0, info, [at[20] + 5000]), want, (gone, index))


class TestALayoutMadeToTakeForever(_Files):
    def test_neighbours_are_one_part(self):
        p = self.write(mkv(cluster(media(3000)), *[void(5)] * 500, cluster(media(3000)), void(9000)))
        size = os.path.getsize(p)
        got = layout.beside_media(p, size)
        self.assertEqual(len(got), 2)
        self.assertEqual(got[-1][1], size)

    def test_a_file_in_too_many_parts_isnt_followed_to_the_end(self):
        p = self.write(mkv(*[cluster(b"abc"), void(5)] * 60))
        with mock.patch.object(layout, "MOST_PARTS", 50):
            self.assertLess(len(layout.beside_media(p, os.path.getsize(p))), 30)
        self.assertEqual(len(layout.beside_media(p, os.path.getsize(p))), 60)

    def test_stop_ends_it(self):
        p = self.write(mkv(cluster(media(3000)), void(2 * MB)))
        with mock.patch.object(checks.layout, "beside_media", return_value=[(0, 10)]):
            checks.proc.ABORT.set()
            self.addCleanup(checks.proc.ABORT.clear)
            with self.assertRaises(checks.proc.Aborted):
                checks._in_media(p, [(100, MB)], 1)

    def test_only_what_lies_in_a_part_is_left_out(self):
        rng = random.Random(3)
        cuts = sorted(rng.sample(range(100_000), 60))
        parts = list(zip(cuts[::2], cuts[1::2]))
        runs = [(rng.randrange(100_000), rng.randrange(1, 9000)) for _ in range(300)]
        want = [(at, n - sum(max(0, min(at + n, b) - max(at, a)) for a, b in parts)) for at, n in runs]
        with mock.patch.object(checks.layout, "beside_media", return_value=parts):
            self.assertEqual(checks._in_media("x", runs, 500), [(at, n) for at, n in want if n >= 500])


def recording(since, until, kind="ts", rate=250_000, number=256, clock=True):
    """A piece of an MPEG recording of noise, whose own clock runs from one second to another. clock: does it say so?"""
    out, noise = [], media(int(rate / 25))
    for n in range(int(round((until - since) * 25))):
        t = int((since + n / 25) * 90000)
        if kind.startswith("mp") and not clock:
            out.append(noise)
        elif kind == "mpg":
            clock = 1 << 46 | (t >> 30) << 43 | 1 << 42 | (t >> 15 & 32767) << 27 | 1 << 26 | (t & 32767) << 11 | 1025
            out.append(b"\0\0\1\xba" + clock.to_bytes(6, "big") + b"\1\x89\xc3\xf8" + noise)
        elif kind == "mpeg1":
            clock = 1 << 37 | (t >> 30) << 33 | 1 << 32 | (t >> 15 & 32767) << 17 | 1 << 16 | (t & 32767) << 1 | 1
            out.append(b"\0\0\1\xba" + clock.to_bytes(5, "big") + b"\x80\1\x8b" + noise)
        else:
            head = bytes([0x47, number >> 8, number & 255])
            packets = [head + b"\x20\xb7\x10" + (t << 15 | 32256).to_bytes(6, "big") + b"\xff" * 176] + \
                [head + b"\x10" + noise[p:p + 184] for p in range(0, len(noise) - 183, 184)]
            before, behind = {"ts": (b"", b""), "m2ts": (b"\1\2\3\4", b""), "204": (b"", b"\5" * 16)}[kind]
            out += [before + p + behind for p in packets[not clock:]]
    return b"".join(out)


class TestARecordingsOwnClock(_Files):
    """Zeros in the middle of a .ts, .m2ts or .mpg: is a part missing, or was it only room nobody used? Where in time they
    are can be hard to find there (with a varying bit rate, a jump close to a hole lands in it), but it has a clock."""

    def look(self, data, at, **kw):
        info = {**INFO, "container": "mpeg" if self.kind.startswith("mp") else "mpegts"}
        with mock.patch.object(checks, "run_tool", side_effect=AssertionError("looked at the picture")):
            return checks.picture_broken_at(self.cfg, self.write(data, "rec.ts"), 1200.0, info, at, **kw)

    def test_what_it_shows(self):
        for self.kind, even in itertools.product(("ts", "m2ts", "204", "mpg", "mpeg1"), (False, True)):
            at = [len(recording(0, 8, self.kind))]
            hole = bytes(5 * MB // 2 - at[0] % 1024 + 512 * (not even))       # (10 seconds of it)

            def film(a, b, c, d, cut=0):
                return recording(a, b, self.kind) + hole + recording(c, d, self.kind)[cut:]
            # A hole from a disk or a download ends at an even place in the file. Where a packet starts somewhere else, the
            # recording paused.
            paused, unsure = (None, True) if even else (False, None)
            for what, answer, *films in (
                    ("a part is missing", True, (0, 8, 18, 26, 77), (0, 8, 13, 21, 77), (0, 8, 30, 38, 77)),
                    ("a part is missing, or it paused there for as long", unsure, (0, 8, 18, 26)),
                    ("the clock runs on", False, (0, 8, 8, 16)),
                    ("it runs on after a pause", paused, (0, 8, 10, 18), (0, 8, 68, 76)),
                    ("it starts anew", paused, (50_000, 50_008, 0.5, 8.5)),
                    ("another recording, much later", paused, (0, 8, 900, 908)),
                    ("a part is missing where the clock starts at 0 again", True, (95430, 95438, 4.3, 12.3, 77)),
                    ("it goes on in the middle of a packet", None, (0, 8, 8, 16, 77), (0, 8, 9, 17, 77), (0, 8, 68, 76, 77),
                     (50_000, 50_008, 0.5, 8.5, 77), (0, 8, 900, 908, 77))):
                for parts in films:
                    with self.subTest(what, kind=self.kind, even=even, parts=parts):
                        for place in (at, [at[0] + MB], [at[0] + 2 * MB]):       # (or somewhere in the zeros)
                            self.assertIs(self.look(film(*parts), place), answer)

    def test_small_pieces(self):
        """A download's lost pieces are often less than a second long."""
        for self.kind, film in itertools.product(("ts", "m2ts", "204", "mpg", "mpeg1"), (8, 2)):       # (seconds between)
            data, at, t = recording(0, 8, self.kind), [], 8
            for n in range(3):
                at.append(len(data) + 70_000)
                data += bytes(200 * KB) + recording(t + 0.8, t + 0.8 + film, self.kind)[77:]
                t += 0.8 + film
            for place in at:
                self.assertIs(self.look(data, [place]), True, (self.kind, film))
            room = recording(0, 8, self.kind) + bytes(200 * KB) + recording(8, 16, self.kind)
            self.assertIs(self.look(room, [len(recording(0, 8, self.kind)) + 70_000]), False)

    def test_a_clock_that_seldom_says_the_time(self):
        """ffmpeg's plain .mpg files can say it every 2 seconds only. What's stored up to the zeros isn't missing."""
        for self.kind, even in itertools.product(("ts", "m2ts", "204", "mpg", "mpeg1"), (False, True)):
            for before, behind in ((1.9, 0), (0, 1.9), (0.9, 0.9)):
                a = recording(0, 8 - before, self.kind) + recording(8 - before, 8, self.kind, clock=False)
                b = recording(8, 8 + behind, self.kind, clock=False) + recording(8 + behind, 16, self.kind)
                for size in (600 * KB, MB, 2 * MB):
                    room = bytes(size - len(a) % 1024 + 512 * (not even))
                    self.assertIsNot(self.look(a + room + b, [len(a) + 1000]), True, (self.kind, before, size))

    def test_unused_room_anywhere(self):
        for self.kind in ("ts", "m2ts", "204", "mpg", "mpeg1"):
            def film(*parts):
                return b"".join(bytes(p) if isinstance(p, int) else recording(*p[:2], self.kind)[p[2]:] for p in parts)
            big, small, a = 700 * KB + 512, 50 * KB, (0, 6, 0)       # (700 KB: 2.9 seconds)
            for what, answer, data in (
                    ("nothing", False, film(a, (6, 12, 0))), ("too little to matter", False, film(a, small, (6, 12, 0))),
                    ("room", True, film(a, big, (6, 12, 0))), ("room at the end", True, film(a, big)),
                    ("a hole", False, film(a, big, (9, 15, 77))),
                    ("a hole, and room", True, film(a, big, (9, 15, 77), big, (15, 21, 0))),
                    ("no clock", True, media(MB) + bytes(big) + media(MB))):
                with self.subTest(what, kind=self.kind):
                    self.assertIs(checks._unused_room(self.write(data, "rec.ts")), answer)

    def test_looking_for_unused_room_ends(self):
        many = self.write(b"".join(media(100 * KB, n) + bytes(100 * KB) for n in range(80)), "rec.ts")
        for answer, looks in ((True, 50), (None, 1)):                            # (so many lost parts are enough)
            with mock.patch.object(checks, "_time_lost", return_value=[answer]) as asked:
                self.assertIs(checks._unused_room(many), answer is None)
                self.assertEqual(asked.call_count, looks)
        with mock.patch.object(checks.proc.ABORT, "is_set", lambda: True), self.assertRaises(checks.proc.Aborted):
            checks._unused_room(many)

    def test_two_rooms_close_together(self):
        """The part of the film between them isn't missing."""
        self.kind = "ts"
        for between, first, second in ((3.8, 1000 * KB, 400 * KB), (7.6, 2010 * KB, 900 * KB), (9, 2 * MB, 2 * MB), (1, MB, MB)):
            a, b, c = recording(0, 8), recording(8, 8 + between), recording(8 + between, 16 + between)
            data = a + bytes(first) + b + bytes(second) + c
            for at in (len(a), len(a) + first // 2, len(a) + first + len(b) + second // 2):
                self.assertIs(self.look(data, [at]), False, (between, at))

    def test_room_at_the_end_is_never_damage(self):
        """A recorder can stop in the middle of a picture. That one is broken, but nothing says that more is missing."""
        for self.kind in ("ts", "m2ts", "204", "mpg", "mpeg1"):
            whole = recording(0, 8, self.kind)
            for part in (whole, whole[:-1000]):
                for room in (2 * MB + 5, 5 * MB):
                    self.assertIsNone(self.look(part + bytes(room), [len(part), len(part) + MB]))

    def test_the_places_with_a_part_missing_are_named(self):
        self.kind, a, b = "ts", recording(0, 8), recording(18, 26)[77:]
        data = a + bytes(5 * MB // 2) + b + bytes(5 * MB // 2) + recording(26, 34)       # (only the first of them)
        first, second = len(a), len(a) + 5 * MB // 2 + len(b)
        found = []
        self.assertIs(self.look(data, [second, first], broken=found), True)
        self.assertEqual(found, [first])
        self.assertIs(self.look(data, [second]), False)
        self.assertIsNone(self.look(data, [second] * 9))                                 # (not every place was looked at)

    def test_when_it_cant_be_told(self):
        self.kind = "ts"
        part, hole = recording(0, 8), bytes(5 * MB // 2)
        other = recording(18, 26, number=300)         # (two recordings, or streams, that can't be compared)
        for data, at in ((media(2 * MB) + hole + media(2 * MB), 2 * MB), (part + hole, len(part)), (hole + part, 0),
                         (part + hole + other, len(part))):
            self.assertIsNone(self.look(data, [at]))
        for at in (len(part), len(part) + 9000):      # (the file got shorter meanwhile)
            self.assertIsNone(self.look(part, [at]))
        with mock.patch("builtins.open", side_effect=OSError(5, "gone")):
            self.assertIsNone(checks.picture_broken_at(self.cfg, "rec.ts", 1200.0, {**INFO, "container": "mpegts"}, [0]))

    def test_what_a_full_read_says(self):
        for self.kind, container in (("ts", "mpegts"), ("mpg", "mpeg")):
            info, a = {**INFO, "container": container}, recording(0, 20, self.kind)
            # (the clock is all there is to go by, and nothing that a second read could confirm)
            for since, status, text in ((30.5, "suspect", "bytes (near 5 MB): data that was never written"),
                                        (20, "suspect", "bytes (near 5 MB), but the picture plays there"),
                                        (22, "suspect", "a part may be missing")):
                path = self.write(a + bytes(5 * MB // 2) + recording(since, since + 20, self.kind)[77 * (since != 20):], "rec.ts")
                r = checks.full_read(self.cfg, path, 1200.0, info)
                self.assertEqual((r["status"], text in r["detail"]), (status, True), r)
            r = checks.full_read(self.cfg, self.write(a[:-500] + bytes(5 * MB // 2), "rec.ts"), 1200.0, info)
            self.assertEqual((r["status"], "a part may be missing" in r["detail"]), ("suspect", True), r)


class TestWhereThePictureIsBroken(_Files):
    """A place in the file is turned into a time, and the picture is decoded there. 1,000 bytes a second, a keyframe
    every 10 seconds, sound halfway between two pictures; no pictures at the times in `gone`, and decoding meets errors
    at the times in `errors`."""

    def look(self, *places, gone=(), errors=(), access=None, start_errors=(), no_index=False,
             sound_gone=(), jumps=True, keys=10, hurt=None, scale=1000, **info):
        """start_errors: errors a decode that starts at these times always gives (the jump's own doing)."""
        def packets(cfg, path, vidx, interval):
            a, _, b = interval.partition("%")
            lo, off = float(a) - 1.5, 0.5 * (vidx == "a:0")
            self.jumps += b == "+#1"
            have = [t for t in range(1200) if t not in (sound_gone if vidx == "a:0" else gone)]
            if not jumps:                        # (every jump lands at the start, and reading goes on from there)
                have = have[:1] if b == "+#1" else [t for t in have if t <= float(b) - 1.5]
                return [(t + off + 1.5, t % keys == 0, int((t + off) * scale)) for t in have]
            if b == "+#1":                       # (without an index: the first packet from there on)
                have = [t for t in have if t >= (min(lo, 604) if no_index else lo)][:1] or have[-1:]
            else:
                have = [t for t in have if lo - 2 <= t <= float(b) - 1.5]
            return [(t + off + 1.5, t % 10 == 0, int((t + off) * 1000)) for t in have]
        self.asked, self.jumps = [], 0

        def decode(cfg, path, start, length, vidx, **kw):
            self.asked.append((start, start + length))
            n = sum(start <= t < start + length for t in errors) + (start in start_errors)
            return {"frames": 100, "video": n, "timeout": False, "access": access}
        with mock.patch.object(checks, "_packets", packets), mock.patch.object(checks, "decode_segment", decode), \
                mock.patch.object(checks, "_start_time", return_value=1.5):
            return checks.picture_broken_at(self.cfg, "x.mkv", 1200.0, {**INFO, "video_duration": 1200.0, **info},
                                            list(places), hurt)

    def test_the_right_moment_is_decoded_from_a_keyframe(self):
        self.assertIs(self.look(605_000), False)
        (a, b), = self.asked
        self.assertEqual(a, 600)
        self.assertTrue(605 <= b < 620, self.asked)

    def test_errors_there_are_damage(self):
        self.assertIs(self.look(605_000, errors=[605]), True)
        self.assertIs(self.look(605_000, errors=[900]), False)                      # (elsewhere)
        self.assertIs(self.look(300_000, 605_000, 900_000, errors=[605]), True)

    def test_a_file_without_an_index(self):
        """A jump past the missing part finds the last picture before it, wherever it was aimed."""
        self.assertIs(self.look(605_000, errors=[605], no_index=True), True)
        self.assertLess(self.asked[0][1], 620)

    def test_a_still_picture_is_no_damage(self):
        """With a variable frame rate nothing is stored while the picture stands still."""
        self.assertIs(self.look(605_000, gone=range(603, 607)), False)

    def test_a_part_without_picture_and_sound_is_missing(self):
        """Some containers are read past a hole without a word: then neither has anything stored there."""
        hole = range(605, 615)
        self.assertIs(self.look(606_000, gone=hole, sound_gone=hole), True)
        self.assertIs(self.look(606_000, gone=hole), False)                          # (the sound runs on: a still picture)
        self.assertIsNone(self.look(606_000, gone=hole, sound_gone=hole, audio=[]))   # (no sound to tell by)
        end = range(1150, 1200)
        self.assertIs(self.look(1160_000, gone=end, sound_gone=end), True)
        self.assertIsNone(self.look(1160_000, gone=end, sound_gone=end, video_duration=None))     # (its length may be a subtitle's)
        self.assertIs(self.look(1160_000, gone=end, sound_gone=end, video_duration=1150.0), False)

    def test_a_file_that_can_only_be_read_from_its_start(self):
        """An AVI that lost its index; and one keyframe for a whole film, too far back to decode up to the place."""
        self.assertIs(self.look(605_000, jumps=False), False)
        self.assertEqual(self.asked[0][0], 600)
        end = range(1150, 1200)
        self.assertIs(self.look(1160_000, jumps=False, gone=end, sound_gone=end), True)
        self.assertIsNone(self.look(605_000, jumps=False, keys=9999))
        self.assertIsNone(self.look(605 * 10 ** 7, jumps=False, scale=10 ** 7))                 # (6 GB to read)

    def test_one_damaged_picture_beside_zeros_that_belong_there(self):
        pcm = {"audio": ["pcm_s24le 6ch"], "container": "mov,mp4"}
        self.assertIsNone(self.look(605_000, errors=[605], **pcm))
        self.assertIs(self.look(605_000, errors=[600, 601, 603, 604, 605], **pcm), True)
        self.assertIs(self.look(305_000, 605_000, errors=[305, 605], **pcm), True)
        gone = range(605, 607)                                                       # (one error, and 2 seconds missing)
        self.assertIs(self.look(605_500, errors=[604], gone=gone, sound_gone=gone, **pcm), True)

    def test_a_last_picture_that_stays_up(self):
        """Shown until the end, when the sound is over already or the pictures come seldom: nothing is missing."""
        end = range(1150, 1200)
        self.assertIsNone(self.look(1160_000, gone=end, sound_gone=range(1100, 1200)))
        self.assertIsNone(self.look(1160_000, gone=[1147, 1148, *end], sound_gone=end))

    def test_errors_belong_to_one_place_only(self):
        """A damaged picture after a black scene: every stretch of zeros in the scene leads up to it."""
        pcm = {"audio": ["pcm_s24le 6ch"], "container": "mov,mp4"}
        scene = [601_000, 602_000, 603_000, 604_000]
        self.assertIs(self.look(*scene, errors=[608], **pcm), False)
        hurt = []
        self.assertIsNone(self.look(*scene, errors=[603], hurt=hurt, **pcm))
        self.assertEqual(len(hurt), 1)

    def test_it_stops_at_the_first_sure_place(self):
        self.look(300_000, 605_000, 900_000, errors=[300, 605, 900])
        self.assertLess(max(b for _a, b in self.asked if b > 299), 1200)
        self.assertEqual([a for a, _b in self.asked if a in (600, 900)], [])

    def test_it_takes_a_limited_time(self):
        clock = iter(range(0, 10 ** 6, 50))
        with mock.patch.object(checks.time, "monotonic", lambda: next(clock)):
            self.assertIsNone(self.look(*range(100_000, 900_000, 100_000)))
        self.assertLess(len(self.asked), 8)

    def test_a_file_that_ends_early_needs_few_jumps(self):
        """Without its index each one reads through the file."""
        end = range(600, 1200)
        self.assertIs(self.look(700_000, gone=end, sound_gone=end), True)
        self.assertLessEqual(self.jumps, 3)

    def test_which_places_are_broken(self):
        for errors, broken, places in (([605], True, [605_000]), (range(1200), None, [300_000, 605_000, 900_000]),
                                       ((), False, [])):
            hurt = []
            self.assertIs(self.look(300_000, 605_000, 900_000, errors=errors, hurt=hurt), broken)
            self.assertEqual(sorted(hurt), places)

    def test_errors_a_jump_makes_itself(self):
        self.assertIsNone(self.look(605_000, start_errors=[600]))

    def test_errors_everywhere_say_nothing_about_this_place(self):
        self.assertIsNone(self.look(605_000, errors=range(1200)))

    def test_what_comes_before_the_first_picture(self):
        self.assertIsNone(self.look(5_000, gone=range(0, 60)))

    def test_playing_at_some_places_is_no_proof_for_all(self):
        self.assertIsNone(self.look(5_000, 605_000, gone=range(0, 60)))
        self.assertIsNone(self.look(*range(100_000, 1_100_000, 50_000)))            # (too many to look at)

    def test_a_missing_part_is_told_by_the_layout(self):
        """Players stop where the next part should start."""
        parts = [cluster(media(300 * KB, i)) for i in range(9)]
        for what, data, gone in (("mkv", mkv(*parts[:3], bytes(1200 * KB), *parts[7:]), True),
                                 ("mkv, its end unknown", mkv(*parts[:3], bytes(1200 * KB), *parts[7:], unknown=True), False),
                                 ("mkv, whole", mkv(*parts), False),
                                 ("mp4", fragments(9, gone=(3,)), True),
                                 ("mp4, from the middle of one", fragments(9)[:700 * KB] + bytes(500 * KB) + fragments(9)[-900 * KB:], True),
                                 ("mp4, whole", fragments(9), False),
                                 ("mp4, room behind it", fragments(9) + bytes(2 * MB), False),
                                 ("mp4, never filled from the middle of one", fragments(9)[:700 * KB] + bytes(2 * MB), True),
                                 ("mp4, zeros in a picture", fragments(1) + box(b"mdat", media(9000) + bytes(2 * MB) + media(9000)), False),
                                 ("mp4 in one piece", FTYP + box(b"moov", media(9000)) + box(b"mdat", media(MB)) +
                                  bytes(2 * MB) + media(9000), False),
                                 ("avi", avi(riff(b"LIST", b"movi" + media(MB)), bytes(2 * MB), media(9000)), False)):
            with self.subTest(what):
                self.assertEqual(layout.unwritten_from(self.write(data)) is not None, gone)

    def test_when_it_cant_be_told(self):
        self.assertIsNone(self.look(605_000, access="in use"))
        self.assertIsNone(self.look())
        self.assertIsNone(checks.picture_broken_at(self.cfg, "x.mkv", 1200.0, {}, [5]))
        with mock.patch.object(checks, "run_tool", side_effect=FileNotFoundError("no ffprobe")):
            self.assertIsNone(checks.picture_broken_at(self.cfg, "x.mkv", 1200.0, INFO, [5]))


class _Film(_Files):
    """A made-up film, four pictures a second, and what ffprobe and ffmpeg say about it."""

    def deep(self, seconds=3600, keys=10, first=0.0, still=(), pause=(), lost=(), gone=(), broken=(), after_jump=0,
             picture_ends=None, times=None, container=MKV, clock=0.0, at=(), setup=False, sample=None, halves=False,
             slow="", delay=0.0, behind=0, garbled=None, ahead=False, structure=0, listed_until=1e9, data=None, **info):
        """keys: seconds between two keyframes, or their times. first: when the picture starts. Of these stretches the
        file has no picture (still), nothing at all (pause), nothing any more (lost), or pictures that can't be decoded
        (gone). broken: pictures that give an error. after_jump: errors each jump into the file gives. setup: does
        ffmpeg complain about pictures before the first keyframe? sample: where the first random sample goes. halves:
        are two stored pictures one that's shown (interlaced)? slow: what ffprobe takes too long to list (in the
        interval it's asked for). delay: pictures are decoded this long before they're shown. behind: they're stored
        this long after the sound of the same time. garbled: pictures that aren't shown and each give an error. ahead:
        pictures are stored in the order they're decoded in, as with B-frames: of four, the last one comes first.
        structure: how many of a decode's errors are about the file's structure. listed_until: where ffprobe's lists
        end. data: what's in the file itself."""
        def of(t, *spans):
            return any(x[0] <= t < x[1] for x in spans if x)
        nothing = [x for x in (pause, lost) if x]
        times = [t / 4 for t in range(int(seconds * 4))] if times is None else times
        pictures = [t for t in times if first <= t < (picture_ends or seconds) and not any(lo <= t < hi for lo, hi in
                                                                                            [x for x in (still,) if x] + nothing)]
        sounds = [t / 4 for t in range(int(seconds * 4)) if not any(lo <= t / 4 < hi for lo, hi in nothing)]
        if not isinstance(keys, (int, float)):
            starts = sorted(keys)
        else:                                         # (a new recording starts with a keyframe)
            since = [first] + [x[1] for x in (pause,) if x]
            starts = [t for t in pictures if any(t >= s and (t - s) % keys == 0 and not (n and s > t) for n, s in
                                                 enumerate(since)) and (t < since[-1] or (t - since[-1]) % keys == 0)]
        indexed = container != TS
        early = {}                                    # (when a picture is stored, if not at its own time)
        for n in range(2, len(pictures) - 3, 4) if ahead else ():
            if not {*pictures[n:n + 4]} & {*starts}:
                early.update({pictures[n + 3]: pictures[n - 2], pictures[n + 1]: pictures[n - 1],
                              pictures[n + 2]: pictures[n + 1]})

        def place(t):                                 # (100 KB for a second; a pause takes no room)
            return int((t - (pause[1] - pause[0] if pause and t >= pause[1] else 0)) * 100_000)

        def place_of(t):                              # (a picture's: next to each other after the last of the sound)
            stored = early.get(t, t) + behind
            return place(stored) if stored < seconds or not behind else place(seconds) + 20_000 * pictures.index(t)

        def tool(cmd, *a, **k):
            if "format=start_time" in cmd:
                return 0, f"{clock}\n", "", False
            if slow and slow in cmd[cmd.index("-read_intervals") + 1]:
                return -1, "", "", True
            lo, hi = cmd[cmd.index("-read_intervals") + 1].split("%")
            only = cmd[cmd.index("-select_streams") + 1] if "-select_streams" in cmd else None

            def order(x):
                return x[0] if x[1] else early.get(x[0], x[0] - 0.01) + behind
            listed = sorted([(t, 0) for t in pictures] + [(t, 1) for t in sounds], key=order)
            if lo:                                    # (the jump goes to the keyframe before, or else to the first;
                lo = float(lo) - clock                # without an index to the picture before)
                to = sorted(starts if indexed else pictures, key=lambda t: early.get(t, t)) or [0.0]
                to = next((t for t in reversed(to) if early.get(t, t) <= lo), to[0])
                if indexed or early.get(to, to) <= lo:
                    listed = [x for x in listed if order(x) >= order((to, 0))]
            listed = [x for x in listed if only in (None, str(x[1])) and x[0] < listed_until]
            if hi.startswith("+#"):
                listed = listed[:int(hi[2:])]
            elif hi:                                  # (it stops at the first one after the end, of any stream)
                end = listed[0][0] + float(hi) if hi.startswith("+") and listed else float(hi) - clock
                listed = listed[:next((n for n, x in enumerate(listed) if x[0] > end), None)]
            return 0, "".join(f"{i},{t + clock:.3f},{(t if i else early.get(t, t)) + clock - (0 if i else delay):.3f},"
                              f"{20_000 if i == 0 else 1000},{place(t) if i else place_of(t)},"
                              f"{'K_' if i or t in starts else '__'}\n" for t, i in listed), "", False

        self.longest = 0.0                            # (the most that was decoded in one go)

        def decode(cfg, p, start, length, vidx, **k):
            self.longest = max(self.longest, length)
            until = start + length if length > 0 else 0.5
            if indexed:
                begin = max((t for t in starts if t <= start), default=min(starts, default=1e9))
            else:
                begin = min((t for t in starts if t - delay >= start - 0.2), default=1e9)
            leap = next((x for x in nothing if x[1] - x[0] > 10 and start < x[1] and x[0] < until and not indexed), None)
            if leap:                                  # (it's closed: what comes after it is shown instead)
                begin = min(begin, leap[1])
                until = max(start, leap[0]) + length + leap[1] - max(start, leap[0])
            through = [t for t in pictures if begin <= t < until and not of(t, gone, garbled)]
            missed = [t for t in pictures if start <= t < min(begin, until)] if setup else []
            n = sum(t in broken for t in through) + (after_jump if start > 0 and through else 0) + \
                sum(start <= t < until and of(t, garbled) for t in pictures)
            lines = 3 * len(missed)
            shown = sum(t >= start for t in through)
            return {"start": start, "frames": (shown + 1) // 2 if halves else shown, "errors": n + lines, "video": n + lines,
                    "audio": 0, "resync": 0, "jump": 0, "sample": ["[h264 @ 0] error while decoding MB 1 1"] * min(n, 1),
                    "rc": 0, "timeout": False, "flooded": False, "primed": bool(k.get("primed")),
                    "reader": min(n, structure), "setup_missing": bool(lines), "setup_lines": lines, "open": "", "detect": None,
                    "elsewhere": bool(leap)}
        said = "".join(f"[h264 @ 0] [error] {x}\n" for x in ("non-existing PPS 0 referenced", "decode_slice_header error",
                                                             "no frame!"))
        opened = {"ok": True, "err": said * 60 if setup else "", "audio": None, "notes": [], "streams": None}
        real = random.uniform

        def uniform(lo, hi):
            return sample if sample is not None and lo <= sample <= hi else lo if sample is not None or at else real(lo, hi)
        with mock.patch.object(checks, "open_report", return_value=opened), \
                mock.patch.object(checks, "decode_segment", decode), mock.patch.object(checks, "run_tool", tool), \
                mock.patch.object(checks.random, "uniform", uniform):
            return checks.deep_check(self.cfg, self.write(data or media(MB), "film"), float(seconds),
                                     {**INFO, "fps": 2.0 if halves else 4.0, "container": container, **info}, True, at=at)


class TestPlacesWithoutPictures(_Film):
    """Healthy files have them, and a sample there decodes nothing. Damage looks different."""

    def suspect(self, *said, **film):
        r = self.deep(**film)
        self.assertEqual(r["status"], "suspect", (film, r))
        self.assertIn("no new picture for a while", r["detail"])
        self.assertIn("(it may stand still, or a part is missing)", r["detail"])

    def corrupt(self, **film):
        r = self.deep(**film)
        self.assertEqual((r["status"], "no frames decode" in r["detail"]), ("corrupt", True), (film, r))

    def test_a_recording_with_unused_room(self):
        """ffmpeg can't read past it: a jump can land there from minutes away and fail, and ffprobe's lists end there. That a
        sample shows nothing is no proof of damage then, wherever it is."""
        room = media(MB) + bytes(100 * KB) + media(MB, 1)
        for container in (TS, "mpeg"):
            for said, film in (("no frames decode at 16.7min", dict(gone=(985, 1010), at=[1000.0])),
                               ("won't decode near its end", dict(gone=(3500, 3600), keys=3, at=[100.0])),
                               ("truncated: file data stops", dict(gone=(3500, 3600), at=[100.0], listed_until=3000))):
                r = self.deep(container=container, **film)
                self.assertEqual((r["status"], said in r["detail"]), ("corrupt", True), r)
                r = self.deep(container=container, data=room, **film)
                self.assertEqual((r["status"], said in r["detail"], "may be unused room" in r["detail"]),
                                 ("suspect", True, True), r)
        self.corrupt(container=MKV, data=room, gone=(985, 1010), at=[1000.0])
        with mock.patch.object(checks, "_unused_room", side_effect=OSError(5, "gone")):
            r = self.deep(container=TS, gone=(985, 1010), at=[1000.0])
            self.assertEqual((r["status"], "gone" in r["detail"]), ("error", True), r)

    def test_a_picture_that_stands_still(self):
        for container in (MKV, MP4, TS):
            for still in ((1000, 1060), (1010.25, 1035), (900, 1500)):
                self.suspect(still=still, at=[1020.0], container=container, clock=1.4)

    def test_a_part_that_takes_too_long_to_list_is_no_damage(self):
        for slow in ("%+#", "%"):
            self.suspect(still=(900, 1500), at=[1020.0], slow=slow)

    def test_a_broken_time_table_costs_no_time(self):
        """It can say that a picture is decoded minutes before it's shown. A file isn't played from there."""
        for container in (MKV, MP4, TS):
            self.deep(still=(1000, 1030), delay=300.0, at=[1010.0], container=container)
            self.assertLess(self.longest, 60, container)

    def test_a_slideshow(self):
        for every in (10, 30, 100):
            for container in (MKV, MP4, TS):
                r = self.deep(times=range(0, 3600, every), keys=range(0, 3600, every * 5), at=[1021.0], container=container)
                self.assertEqual(r["status"], "suspect", (every, container, r))

    def test_slides_stored_out_of_order(self):
        """With B-frames a later slide is stored before the ones shown before it, and ffprobe's listing stops there."""
        for every in (10, 30, 90):
            slides = dict(times=range(0, 3600, every), keys=[0], at=[1021.0], ahead=True)
            for container in (MKV, MP4, TS):
                self.suspect(container=container, **slides)
            self.assertEqual(self.deep(broken=slides["times"], **slides)["status"], "corrupt")
            self.corrupt(lost=(1030, 1100), **slides)
        quarters = [t / 4 for t in range(14400)]
        lecture = dict(times=[t for t in quarters if not 1000 < t < 1300 or t % 30 == 0], ahead=True,
                       keys=[t for t in range(0, 3600, 10) if not 1000 < t < 1300])
        for at in range(1003, 1294, 10):
            for container in (MKV, TS):
                self.suspect(at=[at], container=container, clock=1.4, **lecture)

    def test_slides_that_end_between_two_keyframes(self):
        """In a recording nothing can be shown from there up to the next one."""
        film = dict(times=[t / 4 for t in range(14400) if not 4000 < t < 4480 or t % 80 == 0],
                    keys=[*range(0, 1001, 10), *range(1125, 3600, 10)], container=TS)
        for at in (1112.0, 1116.0):
            self.suspect(at=[at], **film)
            self.corrupt(at=[at], lost=(1110, 1119), **film)
        self.corrupt(at=[1122.0], gone=(1120, 1140), **film)

    def test_the_end_of_a_slideshow(self):
        """With one keyframe, at the start, a listing of its end begins there."""
        r = self.deep(seconds=1200, times=range(0, 1200, 10), keys=[0])
        self.assertEqual((r["status"], "truncated" in r["detail"]), ("suspect", False), r)

    def test_pictures_stored_long_after_the_sound(self):
        slides = dict(times=range(0, 3600, 10), at=[1021.0])
        for container in (MKV, MP4, TS):
            for behind in (20, 60, 70, 200):
                for keys in ([0], range(0, 3600, 50)):
                    self.suspect(keys=keys, container=container, behind=behind, **slides)
            r = self.deep(keys=range(0, 3600, 50), behind=60, broken=slides["times"], container=container, **slides)
            self.assertGreater(r["errors"], 0, r)     # (errors in its slides count as they do anywhere else)

    def test_an_interlaced_recording(self):
        self.suspect(still=(1000, 1060), at=[1020.0], container=TS, halves=True)
        self.corrupt(gone=(1001, 1030), at=[1005.0], container=TS, halves=True)

    def test_a_picture_that_starts_after_the_sound(self):
        for first in (8, 20, 300):
            for container in (MKV, MP4, TS):
                self.suspect(first=first, sample=0.5, container=container, clock=50000.0)

    def test_a_picture_that_starts_long_after_the_sound(self):
        for first, at in ((50, 41.0), (100, 70.0), (300, 200.0)):
            for container in (MKV, MP4, TS):
                self.suspect(first=first, at=[at], container=container, clock=1.4)

    def test_a_picture_that_ends_before_the_sound(self):
        """Only near the end, and only while the file goes on without a gap."""
        for container in (MKV, MP4, TS, "asf"):
            for at in (3501.0, 3520.0, 3555.0):
                self.suspect(picture_ends=3500, at=[at], container=container)
            self.corrupt(picture_ends=3500, broken=[3498.0], at=[3501.0], container=container)
            self.corrupt(picture_ends=3500, gone=(3470, 3500), at=[3501.0], container=container)
            self.corrupt(picture_ends=2600, at=[3000.0], container=container)
        self.corrupt(lost=(3500, 3600), at=[3520.0])
        self.corrupt(picture_ends=3500, lost=(3500, 3540), at=[3501.0])

    def test_two_recordings_joined(self):
        """The clock jumps where the second one starts. What was stored before and after is side by side."""
        for container in (MKV, TS):
            for at in (1001.0, 1003.5):
                self.suspect(pause=(1001, 1011), at=[at], container=container)

    def test_a_recording_that_goes_on_between_two_keyframes(self):
        """Joined, or without reception for 8 seconds: the last picture before the pause is cut short, and those after it
        refer to pictures that aren't there."""
        joined = dict(pause=(1001, 1009), gone=(1009.5, 1016), keys=[*range(0, 1001, 10), *range(1016, 3600, 10)])
        torn = [1000.75, 1009.0, 1009.25]
        for container in (MKV, TS):
            film = dict(joined, container=container, at=[1002.0])
            self.suspect(broken=torn, clock=1.4, **film)
            self.suspect(broken=torn, **{**film, "keys": [*joined["keys"], 1009.25]})      # (still among what's torn)
            for also in (993.0, 1016.5):              # (a moment before or after it, the reception was bad as well)
                self.suspect(broken=[*torn, also], **film)
            self.corrupt(broken=torn, structure=1, **film)
            film.update(pause=(), lost=joined["pause"])
            self.corrupt(broken=torn, **film)
            self.corrupt(broken=torn, **{**film, "keys": range(0, 1001, 10)})
        far = [k for k in joined["keys"] if not 1000 < k < 1070]                     # (too far away to tell)
        self.suspect(broken=torn, at=[1002.0], **{**joined, "keys": far})

    def test_a_recording_that_goes_on_much_later(self):
        """The same, looked at more than a minute after the last picture before the pause."""
        joined = dict(pause=(1001, 1081), gone=(1081.5, 1088), keys=[*range(0, 1001, 10), *range(1088, 3600, 10)])
        torn = [1081.0, 1081.25]
        for container in (MKV, TS):
            for at in (1050.0, 1070.0, 1078.0, 1080.5):
                self.suspect(broken=torn, at=[at], container=container, clock=1.4, **joined)
            film = dict(joined, container=container, at=[1078.0])
            self.suspect(broken=[*torn, 1088.5], **film)
            self.corrupt(broken=torn, structure=1, **film)
            film.update(pause=(), lost=joined["pause"])
            self.corrupt(broken=torn, **film)
        r = self.deep(broken=torn, at=[995.0], container=TS, **{**joined, "gone": ()})
        self.assertIn("a part may be missing", r["detail"])        # (pictures from after the pause are shown there)

    def test_pictures_with_errors_and_no_pause_are_damage(self):
        for container in (MKV, MP4):
            self.corrupt(gone=(1002, 1007.75), broken=[1000.75, 1001.0], at=[1002.0], container=container)

    def test_what_a_jump_alone_says_is_no_damage(self):
        self.suspect(still=(1010.25, 1035), at=[1020.0], after_jump=1)

    def test_a_lost_part_is_damage(self):
        for at in (1001.0, 1003.5, 1020.0):
            self.corrupt(lost=(1001, 1030), at=[at])
            self.corrupt(lost=(1001, 1010), at=[min(at, 1003.5)], container=TS)

    def test_a_leap_in_time_that_ffmpeg_closes(self):
        """In a recording it shows the pictures after a long gap as if they came right away."""
        for at in (997.0, 1001.0, 1020.0):
            r = self.deep(lost=(1001, 1030), at=[at], container=TS)
            self.assertEqual((r["status"], r["bad_at"]), ("suspect", [at]), r)
            self.assertIn("a part may be missing near 16.", r["detail"].replace("17.0", "16.9"))
            self.assertEqual(self.deep(pause=(1001, 1030), at=[at], container=TS)["status"], "ok")

    def test_pictures_that_cant_be_decoded_are_damage(self):
        for container in (MKV, MP4, TS):
            self.corrupt(gone=(1001, 1030), at=[1005.0], container=container)

    def test_errors_beside_a_pause_count_as_anywhere_else(self):
        """Without them the pause is no damage, and with a few it's no more than a few errors are."""
        few, many = [1018.0], [1015 + t / 4 for t in range(20)]
        for container in (MKV, MP4):
            self.suspect(still=(1020, 1060), broken=few, at=[1030.0], container=container)
            r = self.deep(still=(1020, 1060), broken=many, at=[1030.0], container=container)
            self.assertEqual((r["status"], r.get("basis"), r["errors"]), ("corrupt", "errors", 20), r)

    def test_packets_without_picture_or_sound(self):
        """A recording can have them in a pause as well: empty ones that keep its bit rate constant, and tables of what's in
        it. Nothing is missing where they are."""
        def packet(what, head=b"\x10", body=media(184)):
            return bytes([0x47, what >> 8, what & 255]) + head + body
        null, table, tick = packet(0x1FFF, body=b"\xff" * 184), packet(0), packet(17)
        picture, sound = packet(256) * 500, packet(257) * 50
        part = len(picture + sound)

        def together_in(path, between, container=TS):
            stored = [checks._Packet(t, True, at + more, len(picture if not more else sound), n, t) for t, at in
                      ((100.0, 0), (100.5, part), (101.0, 2 * part), (109.0, 3 * part + between), (109.5, 4 * part + between))
                      for n, more in enumerate((0, len(picture)))]
            return checks._side_by_side(path, stored, 101.0, 109.0, 1200.0, {"container": container})

        def together(between, container=TS):
            film = (picture + sound) * 3 + between + (picture + sound) * 2
            return together_in(self.write(film, "rec.ts"), len(between), container)
        clock = packet(256, b"\x20")                  # (the picture's own, but with nothing in it)
        for full in (b"", null * 9000, (null * 5 + table) * 1500, (tick + null) * 4500, table * 9000, clock * 9000,
                     media(77) + null * 9000 + media(99),                     # (it needn't start with a whole one)
                     (b"\1\2\3\4" + null) * 9000, (null + b"\5" * 16) * 9000,  # (.m2ts: each with its time in front)
                     null * 4500 + b"\1" + null * 4500,
                     packet(300) * 9000):                                     # (other programmes, or a regional one)
            self.assertTrue(together(full))
        for lost in (bytes(1692 * KB), media(1692 * KB, 2), null * 4500 + bytes(846 * KB),
                     packet(256, b"\xd0") * 9000, packet(257) * 9000):        # (there's a picture, but it can't be read)
            self.assertFalse(together(lost))
        self.assertFalse(together(null * 9000, MKV))
        looks = []
        with mock.patch.object(checks.proc.ABORT, "is_set", lambda: looks.append(1)):
            self.assertFalse(together(bytes(20 * MB)))
        self.assertLess(len(looks), 3)                # (a big hole isn't read to its end)
        with mock.patch.object(checks.proc.ABORT, "is_set", lambda: True), self.assertRaises(checks.proc.Aborted):
            together(null * 9000)                     # (stopped while it reads, or the drive is gone: that says nothing)
        path = self.write((picture + sound) * 3 + null * 9000 + (picture + sound) * 2, "rec.ts")
        with mock.patch("builtins.open", side_effect=OSError(5, "gone")):
            self.assertIsNone(together_in(path, 188 * 9000))

    def test_a_gap_in_a_recordings_last_minute(self):
        """ffprobe lists nothing behind a big hole in a recording: that looked as if the file ended there."""
        film = dict(seconds=1200, container=TS, at=[1147.0])
        r = self.deep(lost=(1150, 1165), listed_until=1150, **film)
        self.assertEqual((r["status"], "a part may be missing near 19.1min" in r["detail"]), ("suspect", True), r)
        self.assertEqual(self.deep(pause=(1150, 1165), **film)["status"], "ok")

    def test_a_picture_that_is_gone_from_some_point_on_is_damage(self):
        self.corrupt(picture_ends=1000, at=[1500.0])


class TestJumpsBetweenKeyframes(_Film):
    """A recording (.ts) has no index: a jump can land between two keyframes, and nothing decodes until the next."""

    def ts(self, **film):
        return self.deep(**{"seconds": 1200, "container": TS, "clock": 50000.0, **film})

    def test_a_good_recording_is_ok(self):
        for every in (1, 5, 10, 25):
            for seed in range(8):                              # (the samples' places are random)
                random.seed(seed)
                r = self.ts(keys=every)
                self.assertEqual(r["status"], "ok", (every, seed, r))

    def test_a_keyframe_that_is_decoded_long_before_its_time(self):
        """A jump goes by when a picture is decoded. To the keyframe's own time, it would land behind it."""
        for seed in range(8):
            random.seed(seed)
            r = self.ts(keys=20, delay=0.75)
            self.assertEqual(r["status"], "ok", (seed, r))

    def test_one_that_starts_between_two_keyframes(self):
        """The decoder complains about every picture before the first keyframe, also while the file is opened."""
        for seed in range(8):
            random.seed(seed)
            r = self.ts(keys=range(7, 1200, 10), setup=True)
            self.assertEqual(r["status"], "ok", (seed, r))
        r = self.ts(keys=range(7, 1200, 10), setup=True, sample=0.5)
        self.assertEqual((r["status"], r["errors"]), ("ok", 0), r)

    def test_a_picture_that_ends_before_the_sound(self):
        """The last look, just before the picture's own end, can land between keyframes too."""
        r = self.ts(keys=25, picture_ends=975, at=[0.0], video_duration=1000.0)
        self.assertEqual(r["status"], "suspect", r)
        self.assertIn("no keyframe near the video's end", r["detail"])

    def test_the_end_of_one_whose_clock_starts_anywhere(self):
        """As a broadcast's does. Its end was looked for at the wrong time: behind it, or in its first minutes."""
        for clock in (0.0, 17.75, 3000.0, 50000.0):
            for film in ({"picture_ends": 1150}, {"still": (1168, 1177)}):
                with self.subTest(clock=clock, film=film):
                    random.seed(1)                             # (samples away from where the picture ends)
                    self.assertEqual(self.ts(keys=2, clock=clock, **film)["status"], "ok")
            r = self.ts(keys=2, clock=clock, picture_ends=1150, gone=(1100, 1150))
            self.assertEqual((r["status"], "won't decode near its end (19.2min)" in r["detail"]), ("corrupt", True), r)

    def test_one_without_keyframes_to_start_from_is_never_corrupt(self):
        r = self.ts(keys=[0])
        self.assertEqual(r["status"], "suspect", r)
        self.assertEqual(r["detail"].count("no keyframe near"), 1)

    def test_damage_is_remembered_where_it_is(self):
        """The check goes on from the next keyframe. Remembered as the place, that one would be looked at again before a
        replacement, and be fine."""
        r = self.ts(keys=20, garbled=(301, 309), sample=302.0)
        self.assertEqual((r["status"], r["errors"], r["bad_at"]), ("corrupt", 24, [302.0]), r)
        again = self.ts(keys=20, garbled=(301, 309), at=[302.0])
        self.assertEqual((again["status"], again["bad_at"]), ("corrupt", [302.0]), again)

    def test_missing_data_is_still_damage(self):
        for seed in range(8):
            random.seed(seed)
            r = self.ts(lost=(300, 700))
            self.assertEqual((r["status"], "a part may be missing" in r["detail"]), ("suspect", True), (seed, r))
        self.assertEqual(self.ts(lost=(300, 309), sample=301.0)["status"], "corrupt")


class TestARecordingWhosePictureStartsLate(_Files):
    """ffmpeg looks at a file's first 5 MB. Without a keyframe there, it doesn't know the picture's size: nothing decodes
    after a jump until the next keyframe, and jumps go by the sound."""
    LATE = ("[mpegts @ 0] [warning] Could not find codec parameters for stream 0 (Video: h264 ([27][0][0][0] / 0x001B), "
            "none): unspecified size\n")

    def cmds(self, found_after=True, first=LATE):
        """The commands of a deep check and a second count of such a file. found_after: does looking further help?"""
        self.cfg["general"].update(ffmpeg="ffmpeg", ffprobe="ffprobe")
        cmds = []

        def tool(cmd, *a, **k):
            cmds.append(cmd)
            if "stream=index,codec_type,codec_name:stream_disposition=attached_pic" in cmd:
                return 0, json.dumps({"streams": [{"index": 0, "codec_type": "video", "codec_name": "h264"}]}), "", False
            if cmd[0] != self.cfg["general"]["ffmpeg"]:
                return 0, "0\n" if "format=start_time" in cmd else "", "", False
            said = "" if "-probesize" in cmd and found_after else first
            return 0, "frame=144\n", said + "[info] Input #0, mpegts, from 'x':\n", False
        path = self.write(media(MB), "late.ts")
        with mock.patch.object(checks, "run_tool", tool):
            r = checks.deep_check(self.cfg, path, 3600.0, {**INFO, "container": TS}, True)
            checks.confirm_errors(self.cfg, path, 3600.0, 0, info={**INFO, "container": TS})
        self.assertEqual(r["status"], "ok", r)
        opened = [c for c in cmds if c[0] == self.cfg["general"]["ffmpeg"] and "-t" not in c]
        return opened, [c for c in cmds if "-t" in c and "concat" not in c]

    def test_ffmpeg_looks_further_into_it(self):
        opened, decoded = self.cmds()
        self.assertEqual(["-probesize" in c for c in opened], [False, True] * 2)
        self.assertGreater(len(decoded), 10)
        for c in decoded:
            self.assertLess(c.index("-probesize"), c.index("-i"), c)

    def test_only_when_it_helps_and_is_needed(self):
        opened, decoded = self.cmds(found_after=False)
        self.assertEqual(["-probesize" in c for c in opened], [False, True] * 2)
        self.assertFalse(any("-probesize" in c for c in decoded))
        for said in ("", self.LATE.replace("stream 0 (Video: h264", "stream 2 (Video: png"),
                     self.LATE.replace("Video", "Audio")):
            opened, decoded = self.cmds(first=said)
            self.assertFalse(any("-probesize" in c for c in opened + decoded), said)


class _Scan(_Rules):
    """A real library folder; quick and deep checks pass, checksums are really read."""

    def setUp(self):
        super().setUp()
        for f in self.files[1:]:
            os.remove(f)
        self.path = self.files[0]
        self.files[:] = [self.path]
        self.confirm(OK)
        p = mock.patch.object(checks, "picture_broken_at", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def put(self, data, age_days=30):
        with open(self.path, "wb") as f:
            f.write(data)
        t = time.time() - age_days * 86400
        os.utime(self.path, (t, t))
        engine.sync_inventory(self.con, self.ctx)
        self.con.execute("UPDATE files SET changed_at=NULL")
        self.con.commit()

    def scan(self):
        return engine.run_checks(self.con, self.ctx, engine.Budget(self.ctx, respect_hours=False))

    def row(self):
        return self.con.execute("SELECT * FROM files").fetchone()


class TestDamageOnlyTheFullReadFinds(_Scan):
    HOLE = media(6 * MB) + bytes(3 * MB) + media(3 * MB)

    def test_it_is_confirmed_by_reading_it_again(self):
        self.put(self.HOLE)
        self.scan()
        self.assertEqual((self.row()["verdict"], self.row()["hash_status"]), ("corrupt", "corrupt"))
        self.arr.files = self.files
        out = self.plan()
        self.assertEqual(out[0]["outcome"], "replaced", out)

    def test_it_is_not_replaced_when_the_second_read_is_fine(self):
        self.put(media(12 * MB))
        self.con.execute("UPDATE files SET probe_status='ok', deep_status='ok', hash_status='corrupt', "
                         "hash_detail='3 MiB of the file are zero bytes', verdict='corrupt'")
        self.con.commit()
        self.assertEqual(self.plan()[0]["outcome"], "skipped")
        self.assertEqual(self.arr.writes, [])
        self.assertTrue(os.path.exists(self.path))

    def test_a_picture_that_plays_there_is_not_replaced(self):
        self.put(self.HOLE)
        self.scan()
        with mock.patch.object(checks, "picture_broken_at", return_value=False):
            self.assertEqual(self.plan()[0]["outcome"], "skipped")
        self.assertEqual((self.arr.writes, os.path.exists(self.path)), ([], True))
        self.assertEqual(self.row()["hash_status"], "suspect")          # (what this read found counts now)

    def test_a_long_read_waits_for_the_checks(self):
        """Reading a big file again before the checks could take a whole scan, every scan."""
        self.put(self.HOLE)
        self.scan()

        with self.long_one_done_lately(), mock.patch.object(engine, "SLOW_READ", 1000.0):
            self.assertIn("one long file a week", self.first(10)["note"])
            self.assertEqual(self.plan()[0]["outcome"], "replaced")      # (after the checks it goes ahead)

    def long_one_done_lately(self):
        """Another file had this week's turn."""
        store.set_counter(self.con, "long_read", now())
        return mock.MagicMock()

    def test_it_isnt_put_off_for_ever(self):
        """Where the checks fill every scan, a long read goes first once a week."""
        self.put(self.HOLE)
        self.scan()
        self.week_later(0)
        with mock.patch.object(engine, "SLOW_READ", 1000.0), \
                mock.patch.object(checks, "full_read", side_effect=engine.proc.Aborted):
            self.assertIn("paused", self.first(10)["note"])                # (tried, and cut off by the end of the hours)
            self.assertIn("read again", self.first(10)["note"])
        self.assertIn("read again", self.first(600)["note"])               # (also when it should fit: it didn't)
        self.week_later(8)
        self.assertEqual(self.first(600)["outcome"], "replaced")

    def test_a_stop_of_yours_doesnt_put_it_off(self):
        self.put(self.HOLE)
        self.scan()
        for speed in (engine.SLOW_READ, 1000.0):                           # (one that fits, and one that needs the turn)
            budget = engine.Budget(self.ctx, minutes=600 if speed > 1000 else 10)

            def stopped(*a, **k):
                budget.reason = "user"
                raise engine.proc.Aborted
            with mock.patch.object(checks, "full_read", stopped), mock.patch.object(engine, "SLOW_READ", speed):
                engine.plan_replacements(self.con, self.ctx, True, 5, budget, before_checks=True)
                self.assertIsNone(self.row()["fresh_left"])
                self.con.execute("UPDATE files SET hash_again=1")
                engine.run_checks(self.con, self.ctx, budget)
                self.assertIsNone(self.row()["fresh_left"])
                self.assertEqual(store.counter(self.con, "long_read"), 0)
                self.con.execute("UPDATE files SET hash_again=NULL")
        self.assertEqual(self.first(600)["outcome"], "replaced")

    def test_a_turn_not_used_is_given_back(self):
        """Tdarr has the file open when its turn comes."""
        self.put(self.HOLE)
        self.scan()
        self.con.execute("UPDATE files SET hash_again=1")
        self.con.commit()
        with mock.patch.object(engine, "SLOW_READ", 1000.0), \
                mock.patch.object(engine, "tdarr_busy", return_value={key_of(self.path)}):
            engine.run_checks(self.con, self.ctx, engine.Budget(self.ctx, minutes=10))
        self.assertEqual((self.row()["hash_again"], self.row()["fresh_left"]), (1, None))
        self.assertEqual(store.counter(self.con, "long_read"), 0)

    def test_only_a_read_before_the_checks_uses_a_turn(self):
        """Started last and cut off by the end of every scan, it would never come first."""
        self.put(self.HOLE)
        self.scan()
        with mock.patch.object(checks, "full_read", side_effect=engine.proc.Aborted):
            self.assertIn("paused", self.plan()[0]["note"])
            self.assertIsNone(self.row()["fresh_left"])
            self.con.execute("UPDATE files SET hash_again=1")
            with self.long_one_done_lately(), mock.patch.object(engine, "SLOW_READ", 1000.0):
                engine.run_checks(self.con, self.ctx, engine.Budget(self.ctx, minutes=10))
            self.assertIsNone(self.row()["fresh_left"])

    def test_a_long_read_waits_also_when_samples_found_it_before(self):
        """The samples don't confirm it this time, so the whole file has to be read."""
        self.put(self.HOLE)
        self.scan()
        self.con.execute("UPDATE files SET deep_status='corrupt', deep_detail='x'")
        self.con.commit()
        with self.long_one_done_lately(), mock.patch.object(engine, "SLOW_READ", 1000.0), \
                mock.patch.object(checks, "full_read") as read:
            self.assertIn("read again", self.first(10)["note"])
        read.assert_not_called()

    def turns(self, minutes=60):
        return engine._LongReads(self.con, engine.Budget(self.ctx, minutes=minutes))

    def waiting(self, **left):
        """Files with a long read each: days since their last turn (None: none yet)."""
        self.con.execute("DELETE FROM files")
        for name, days in left.items():
            self.con.execute("INSERT INTO files(pkey, path, size, fresh_left) VALUES(?,?,?,?)",
                             (name, name, 10 ** 12, None if days is None else now() - days * 86400))
        store.set_counter(self.con, "long_read", max((now() - d * 86400 for d in left.values() if d is not None), default=0))
        self.con.commit()
        return {r["pkey"]: r for r in self.con.execute("SELECT * FROM files")}

    def test_the_turn_goes_round(self):
        f = self.waiting(a=8, b=None)
        turns = self.turns()
        self.assertFalse(turns.first(f["a"]))                              # (one that never fits would take them all)
        self.assertTrue(turns.first(f["b"]))
        for left, goes in (({"a": 15}, True), ({"a": None, "b": 3}, False),
                           ({"a": None, "b": -1000}, True), ({"a": -1000}, True)):         # (the clock was wrong)
            f = self.waiting(**left)
            self.assertEqual(self.turns().first(f["a"]), goes, left)

    def test_the_turn_is_kept_when_its_file_is_gone(self):
        """Replaced, its row goes: the next long read still waits a week."""
        f = self.waiting(a=None, b=None)
        self.assertTrue(self.turns().first(f["a"]))
        self.con.execute("DELETE FROM files WHERE pkey='a'")
        self.assertFalse(self.turns().first(f["b"]))

    def test_a_file_you_marked_takes_no_scan_for_itself(self):
        """Marked Replace, but nothing can replace it: its long read waits for a turn like the others."""
        f = self.waiting(a=1)
        self.con.execute("UPDATE files SET user_override='replace'")
        self.assertFalse(self.turns().first(self.con.execute("SELECT * FROM files").fetchone()), f)

    def test_a_new_files_first_checksum_is_no_long_read(self):
        self.put(media(3 * MB), age_days=1)
        with mock.patch.object(checks, "full_read", side_effect=engine.proc.Aborted):
            self.scan()
        self.assertIsNone(self.row()["fresh_left"])

    def test_the_one_that_waited_longest_goes_first(self):
        """In the scan's own checks, and before a replacement; each time only one gets the turn."""
        self.put(self.HOLE)
        self.scan()
        other = os.path.join(os.path.dirname(self.path), "another.mkv")
        with open(other, "wb") as f:
            f.write(self.HOLE)
        os.utime(other, (time.time() - 40 * 86400,) * 2)
        self.files.append(other)
        engine.sync_inventory(self.con, self.ctx)
        self.con.execute("UPDATE files SET changed_at=NULL")
        self.scan()
        for first, last in ((self.path, other), (other, self.path)):
            self.con.execute("UPDATE files SET fresh_left=?, hash_again=1 WHERE pkey=?", (now() - 15 * 86400, key_of(last)))
            self.con.execute("UPDATE files SET fresh_left=NULL, hash_again=1 WHERE pkey=?", (key_of(first),))
            for go in (lambda: engine.run_checks(self.con, self.ctx, engine.Budget(self.ctx, minutes=10)),
                       lambda: (self.con.execute("UPDATE files SET hash_again=NULL"),
                                engine.plan_replacements(self.con, self.ctx, True, 5,
                                                         engine.Budget(self.ctx, minutes=10), before_checks=True))):
                store.set_counter(self.con, "long_read", 0)
                self.con.commit()
                with mock.patch.object(engine, "SLOW_READ", 1000.0), \
                        mock.patch.object(checks, "full_read", side_effect=engine.proc.Aborted) as read:
                    go()
                self.assertEqual(read.call_args_list[0][0][1], first)
                self.con.execute("UPDATE files SET fresh_left=NULL WHERE pkey=?", (key_of(first),))

    def test_long_reads_get_a_quarter_of_a_scan(self):
        f = self.waiting(a=None, b=None, c=None, d=None)
        with mock.patch.object(engine, "SLOW_READ", 10 ** 12 / 600):                      # (10 minutes each)
            turns = self.turns(100)
            self.assertEqual([turns.first(f[k]) for k in "abcd"], [True, True, True, False])   # (two fit, one has the turn)
            self.assertEqual([k for k in "abcd" if self.con.execute(
                "SELECT fresh_left FROM files WHERE pkey=?", (k,)).fetchone()[0]], ["c"])

    def first(self, minutes):
        return engine.plan_replacements(self.con, self.ctx, True, 5, engine.Budget(self.ctx, minutes=minutes),
                                        before_checks=True)[0]

    def week_later(self, days):
        self.con.execute("UPDATE files SET fresh_left=fresh_left-?", (days * 86400,))
        self.con.execute("UPDATE counters SET value=value-? WHERE name='long_read'", (days * 86400,))
        self.con.commit()

    def test_a_finding_too_big_to_read_again_doesnt_stop_the_checks(self):
        """It's due to be read again and doesn't fit in a scan: the other files are still checked."""
        self.put(self.HOLE)
        self.scan()
        self.con.execute("UPDATE files SET hash_again=1, fresh_left=?", (now(),))
        self.con.commit()
        budget = engine.Budget(self.ctx, minutes=1)
        with self.assertLogs(engine.log, "INFO") as logs:
            engine.run_checks(self.con, self.ctx, budget)
        phases = [m.split("phase: ")[1] for m in logs.output if "phase: " in m]
        self.assertEqual(phases, ["hash backlog files: 1"])                # (after everything else, not first)
        self.assertIsNone(self.row()["hash_again"])

    def test_a_changed_checksum_has_to_be_the_same_again(self):
        self.put(media(3 * MB))
        self.scan()
        self.ctx.cfg["fingerprint"]["changed_verdict"] = "corrupt"
        st = os.stat(self.path)
        with open(self.path, "r+b") as f:
            f.seek(MB)
            f.write(b"\xff\xff\xff")
        os.utime(self.path, (st.st_atime, st.st_mtime))
        self.con.execute("UPDATE files SET hash_at=1")
        self.con.commit()
        self.assertEqual(self.scan()["bitrot"], 1)
        self.assertEqual(self.row()["verdict"], "corrupt")
        seen = self.row()["hash_seen"]
        self.con.execute("UPDATE files SET hash_seen='something else'")
        self.con.commit()
        self.assertEqual(self.plan()[0]["outcome"], "skipped")
        self.con.execute("UPDATE files SET hash_seen=?, queued=NULL", (seen,))
        self.con.commit()
        self.assertEqual(self.plan()[0]["outcome"], "replaced")


class TestChecksumResults(_Scan):
    def test_a_file_that_cant_be_read_is_shown_and_tried_again(self):
        self.put(media(3 * MB))
        broken = OSError(23, "Data error (cyclic redundancy check)")
        with mock.patch.object(checks, "fingerprint", side_effect=broken):
            with self.assertLogs(engine.log, "WARNING") as logs:
                self.scan()
        r = self.row()
        self.assertEqual((r["verdict"], r["hash_status"], r["hash"]), ("suspect", None, None))
        self.assertIn("cyclic redundancy check", reports.problem_text(r))
        self.assertIn("cyclic redundancy check", " ".join(logs.output))
        with mock.patch.object(checks, "fingerprint") as again:
            self.scan()
            again.assert_not_called()                          # (not every scan of the same night)
        self.con.execute("UPDATE files SET hash_error_at=hash_error_at-7*3600")
        self.con.commit()
        self.scan()
        r = self.row()
        self.assertEqual((r["verdict"], r["hash_status"], r["hash_error"]), ("ok", "ok", None))

    def test_a_checksum_due_again_that_cant_be_read(self):
        self.put(media(3 * MB))
        self.scan()
        first = self.row()["hash"]
        self.con.execute("UPDATE files SET hash_at=1")
        self.con.commit()
        with mock.patch.object(checks, "fingerprint", side_effect=OSError(21, "The device is not ready")):
            self.scan()
        r = self.row()
        self.assertEqual((r["verdict"], r["hash"], r["hash_at"]), ("suspect", first, 1))      # (the baseline stays)
        self.con.execute("UPDATE files SET hash_error_at=1")
        self.con.commit()
        self.scan()
        self.assertEqual((self.row()["verdict"], self.row()["hash_error"]), ("ok", None))

    def test_a_file_edited_after_the_listing_is_not_bitrot(self):
        self.put(media(3 * MB))
        self.scan()
        with open(self.path, "r+b") as f:                       # (same size, a newer date)
            f.write(b"\xff\xff\xff")
        self.con.execute("UPDATE files SET hash_at=1")
        self.con.commit()
        self.assertEqual(self.scan()["bitrot"], 0)
        self.assertEqual(self.row()["verdict"], "ok")
        engine.sync_inventory(self.con, self.ctx)
        self.assertIsNone(self.row()["verdict"])                # the next listing has it checked again

    def test_a_gap_stays_suspect_after_a_recheck(self):
        self.put(media(2 * MB) + bytes(MB + 100 * KB) + media(MB))
        self.scan()
        self.assertEqual(self.row()["verdict"], "suspect")
        store.queue_recheck(self.con, [key_of(self.path)])
        store.start_queued_rechecks(self.con)
        self.scan()
        self.assertEqual((self.row()["deep_status"], self.row()["verdict"]), ("ok", "suspect"))

    def test_results_from_before_are_judged_again(self):
        self.old_finding(media(3 * MB))
        self.assertEqual(self.row()["verdict"], "corrupt")       # (it stands until it's read again)
        self.assertEqual(self.plan(), [])                        # ... and nothing is replaced on it meanwhile
        self.assertEqual(self.scan()["fingerprinted"], 1)
        self.assertEqual((self.row()["verdict"], self.row()["hash_again"]), ("ok", None))

    def old_finding(self, data, **cols):
        """A result an earlier version left, and the upgrade."""
        self.put(data)
        cols = {"probe_status": "ok", "probe_at": now(), "deep_status": "ok", "deep_at": now(), "verdict": "corrupt",
                "hash_status": "corrupt", "hash_at": now(), "hash_detail":
                    "5 MiB of the file are zero bytes (unwritten data: ...)", **cols}
        self.con.execute(f"UPDATE files SET {', '.join(c + '=?' for c in cols)}", list(cols.values()))
        self.con.execute("PRAGMA user_version=16")
        self.con.commit()
        store.connect().close()
        self.assertEqual(self.con.execute("PRAGMA user_version").fetchone()[0], 17)

    def test_a_real_finding_from_before_is_never_lost(self):
        """Also with checksums, or checking them again, switched off, and when you ask for a re-check yourself."""
        hole = media(3 * MB) + bytes(4 * MB) + media(3 * MB)
        for setting in ({"enabled": False}, {"verify_days": 0}, {}):
            for asked in (False, True):
                with self.subTest(setting=setting, asked=asked):
                    self.ctx.cfg["fingerprint"].update({"enabled": True, "verify_days": 90, **setting})
                    self.con.execute("DELETE FROM files")
                    self.old_finding(hole + bytes([1 + asked]) * (1 + len(setting)))
                    if asked:
                        store.queue_recheck(self.con, [key_of(self.path)])
                        store.start_queued_rechecks(self.con)
                    with mock.patch.object(checks, "full_read", side_effect=OSError(21, "not ready")):
                        self.scan()                                              # (not read this time)
                    self.assertEqual(self.row()["verdict"], "corrupt")
                    self.con.execute("UPDATE files SET hash_error_at=1, hash_again=1")
                    self.con.commit()
                    found = self.scan()
                    self.assertEqual((self.row()["verdict"], self.row()["hash_again"]), ("corrupt", None))
                    self.assertIn("4.0 MB", self.row()["hash_detail"])
                    self.assertEqual(found["new_corrupt"], [])                   # (known before: not a new find)

    def test_a_gap_with_checking_again_switched_off(self):
        self.ctx.cfg["fingerprint"]["verify_days"] = 0
        self.test_a_gap_stays_suspect_after_a_recheck()

    def test_the_upgrade_leaves_what_the_deep_check_found(self):
        odd = "1 of 16 sampled blocks is all zero bytes"
        none = {"hash_status": None, "hash_detail": None, "probe_status": "suspect", "probe_detail": odd}
        self.old_finding(media(3 * MB), **none, deep_status="corrupt", deep_detail="no frames decode at 1.1min")
        self.assertIsNone(self.row()["queued"])
        self.old_finding(media(3 * MB, 2), **none, deep_status="ok")
        self.assertEqual(self.row()["queued"], "recheck")

    def test_a_recheck_looks_where_the_damage_was(self):
        self.put(media(3 * MB))
        self.con.execute("UPDATE files SET deep_bad='[75.5]'")
        self.con.commit()
        asked = []
        with mock.patch.object(checks, "deep_check", lambda *a: asked.append(a) or dict(OK)):
            self.scan()
        self.assertEqual(asked[0][-1], [75.5])

    def test_a_check_that_could_not_read_the_file_keeps_the_places(self):
        self.put(media(3 * MB))
        for res, kept in (({"status": "error", "detail": "couldn't read the file"}, [75.5]), (dict(OK, bad_at=[]), [])):
            self.con.execute("UPDATE files SET deep_bad='[75.5]', deep_at=NULL, deep_status=NULL")
            self.con.commit()
            with mock.patch.object(checks, "deep_check", return_value=res):
                self.scan()
            self.assertEqual(json.loads(self.row()["deep_bad"]), kept, res)

    def test_a_read_error_goes_when_checksums_are_switched_off(self):
        self.put(media(3 * MB))
        with mock.patch.object(checks, "fingerprint", side_effect=OSError(13, "Permission denied")):
            self.scan()
        self.assertEqual(self.row()["verdict"], "suspect")
        self.ctx.cfg["fingerprint"]["enabled"] = False
        self.scan()
        self.assertEqual((self.row()["verdict"], self.row()["hash_error"]), ("ok", None))

    def test_a_read_error_is_tried_again_with_checking_again_switched_off(self):
        self.put(media(3 * MB))
        self.scan()
        self.ctx.cfg["fingerprint"]["verify_days"] = 0
        self.con.execute("UPDATE files SET hash_error='x', hash_error_at=hash_at+1, verdict='suspect'")
        self.con.commit()
        with mock.patch.object(engine, "now", lambda: now() + 7 * 3600):
            self.scan()
        self.assertEqual(self.row()["verdict"], "ok")

    def test_an_old_read_error_left_behind_by_going_back(self):
        """An earlier version takes the checksum but doesn't know the note."""
        self.put(media(3 * MB))
        self.scan()
        self.con.execute("UPDATE files SET hash_error='x', hash_error_at=hash_at-5")
        self.con.commit()
        self.assertEqual(store.refresh_verdict(self.con, key_of(self.path)), "ok")
        self.assertEqual(reports.problem_text(self.row()), "")

    def test_a_new_copy_that_cant_be_read_says_so(self):
        self.put(media(3 * MB))
        with mock.patch.object(checks, "fingerprint", side_effect=OSError(23, "cyclic redundancy check")):
            self.scan()
        a = {"id": 1, "pkey": "x", "new_path": self.path, "arrived_at": 1, "updated": 1}
        why, todo, final = engine._new_copy_trouble(self.con, a, True)
        self.assertIn("cyclic redundancy check", why)
        self.assertNotIn("media server", why)
        self.assertIn("Don't delete the original", todo)
        self.assertFalse(final)

    def test_a_long_reason_isnt_cut_off(self):
        self.put(media(3 * MB))
        long = "The request could not be performed because of an I/O device error"
        with mock.patch.object(checks, "fingerprint", side_effect=OSError(23, long)):
            self.scan()
        a = {"id": 1, "pkey": "x", "new_path": self.path, "arrived_at": 1, "updated": 1}
        why, _todo, _final = engine._new_copy_trouble(self.con, a, True)
        self.assertTrue(why.endswith(long + ")"), why)

    def test_a_recheck_that_cant_read_the_file_reads_it_once(self):
        self.put(media(3 * MB))
        self.scan()
        for again in (None, 1):
            store.queue_recheck(self.con, [key_of(self.path)])
            store.start_queued_rechecks(self.con)
            self.con.execute("UPDATE files SET hash_error=NULL, hash_error_at=NULL, hash_again=?, hash_status=?",
                             (again, "corrupt" if again else "ok"))
            self.con.commit()
            with mock.patch.object(checks, "fingerprint", side_effect=OSError(23, "bad")) as read:
                self.scan()
            store.finish_rechecks(self.con)
            self.assertEqual(read.call_count, 1, again)

    def test_the_log_says_still_corrupt_only_when_it_was_found_again(self):
        self.put(TestDamageOnlyTheFullReadFinds.HOLE)
        self.scan()
        store.queue_recheck(self.con, [key_of(self.path)])
        store.start_queued_rechecks(self.con)
        with self.assertLogs(engine.log, "WARNING") as logs:
            self.assertEqual(self.scan()["new_corrupt"], [])
        still = [m for m in logs.output if "STILL CORRUPT" in m]
        self.assertEqual(len(still), 1, logs.output)
        self.assertIn("zero bytes", still[0])

    def test_file_details_say_why_and_when(self):
        self.put(TestDamageOnlyTheFullReadFinds.HOLE)
        self.scan()
        self.con.execute("UPDATE files SET hash_at=1000000000")
        self.con.commit()
        text = "\n".join(reports.whole_file_lines(self.row()))
        self.assertIn("zero bytes", text)
        self.assertIn(reports.fmt_ts(1000000000), text)
        self.con.execute("UPDATE files SET hash_error=?, hash_error_at=1700000000",
                         ("couldn't read the file (bad sector). This isn't damage",))
        self.con.commit()
        first, second = reports.whole_file_lines(self.row())
        self.assertIn("zero bytes", first)
        self.assertIn(reports.fmt_ts(1000000000), first)
        self.assertIn(reports.fmt_ts(1700000000), second)
        self.assertIn("bad sector", second)
        self.con.execute("UPDATE files SET hash_status=NULL, hash_detail=NULL, hash_at=NULL, hash_error=NULL")
        self.assertEqual(reports.whole_file_lines(self.row()), ["Whole file: not yet"])

    def changed_on_disk(self, at=MB, new=b"\xff\xff\xff"):
        st = os.stat(self.path)
        with open(self.path, "r+b") as f:
            f.seek(at)
            f.write(new)
        os.utime(self.path, (st.st_atime, st.st_mtime))
        self.con.execute("UPDATE files SET hash_at=1000000000")
        self.con.commit()

    def test_a_changed_checksum_has_the_date_it_was_found(self):
        """And when the file was last fine is said also after a re-check."""
        self.put(media(3 * MB))
        self.scan()
        self.changed_on_disk()
        good = reports.fmt_ts(1000000000)
        for _again in range(2):
            self.scan()
            (line,) = reports.whole_file_lines(self.row())
            self.assertTrue(line.startswith(f"Whole file ({reports.fmt_ts(now(), False)}"), line)
            self.assertIn(f"last verified {good}", line)
            store.finish_rechecks(self.con)
            store.queue_recheck(self.con, [key_of(self.path)])
            store.start_queued_rechecks(self.con)
            self.assertIn("to be read again", reports.whole_file_lines(self.row())[0])

    def test_a_change_found_after_a_recheck_has_no_date_before(self):
        self.put(media(3 * MB))
        self.scan()
        self.changed_on_disk()
        self.con.execute("UPDATE files SET hash_at=0")
        self.scan()
        self.assertNotIn("last verified", self.row()["hash_detail"])
        self.ctx.cfg["fingerprint"]["changed_verdict"] = "corrupt"
        self.con.execute("UPDATE files SET hash_status='corrupt', verdict='corrupt'")
        self.con.commit()
        with mock.patch.object(engine, "_same_after_check", return_value=False) as confirmed:
            self.plan()
        confirmed.assert_called_once()
        self.assertNotIn("last verified", self.row()["hash_detail"])

    def test_a_changed_checksum_from_an_earlier_version(self):
        """It kept the date of the last good read; when the file's result changed is closer."""
        self.old_finding(media(3 * MB), hash_status="suspect", verdict="suspect", hash_at=1000000000, verdict_at=1700000000,
                         hash_detail="checksum changed (last verified x) although the file wasn't modified: silent "
                                     "corruption (bitrot)")
        self.assertIn(reports.fmt_ts(1700000000), reports.whole_file_lines(self.row())[0])

    def test_a_good_file_nothing_will_read_again(self):
        self.put(media(3 * MB))
        self.scan()
        store.queue_recheck(self.con, [key_of(self.path)])
        store.start_queued_rechecks(self.con)
        self.assertEqual(reports.whole_file_lines(self.row()), ["Whole file (read earlier): ok"])

    def test_data_lost_later_isnt_blamed_on_the_download(self):
        self.put(media(12 * MB))
        self.scan()
        self.changed_on_disk(4 * MB, bytes(3 * MB))
        self.assertEqual(self.scan()["bitrot"], 1)
        r = self.row()
        self.assertEqual(r["hash_status"], "corrupt")
        self.assertIn("3.0 MB of the file are zero bytes", r["hash_detail"])
        self.assertIn("bitrot", r["hash_detail"])
        self.assertNotIn("download", r["hash_detail"])
        self.assertNotIn("never written", r["hash_detail"])
        self.assertEqual(self.con.execute(reports.BITROT_SQL).fetchone()[0], 1)

    def test_reasons_about_a_new_copy_end_where_a_part_ends(self):
        self.put(media(3 * MB))
        self.scan()
        a = {"id": 1, "pkey": "x", "new_path": self.path, "arrived_at": 1, "updated": 1}
        part = "3.0 MB of the file are zero bytes (near 4 MB) and the picture is broken there"
        self.con.execute("UPDATE files SET verdict='suspect', deep_status='suspect', deep_detail=?",
                         ("; ".join([part] * 4),))
        why, _todo, _final = engine._new_copy_trouble(self.con, a, True)
        self.assertTrue(why.endswith(f"{part}; {part}"), why)
        self.con.execute("UPDATE files SET deep_status='error', deep_detail=?",
                         ("couldn't read the file (" + "long " * 30 + "reason). This isn't damage: the drive may",))
        why, _todo, _final = engine._new_copy_trouble(self.con, a, True)
        self.assertTrue(why.endswith("reason)"), why)

    def test_two_checks_finding_the_same_say_it_once(self):
        self.put(media(3 * MB))
        same = "cut off: 200.0 KB of its 291.7 MB are missing at the end"
        self.con.execute("UPDATE files SET probe_status='suspect', probe_detail=?, deep_status='suspect', deep_detail=?",
                         (same, same + "; only 3/144 frames decode at 1.0min"))
        self.assertEqual(reports.problem_text(self.row()), same + "; only 3/144 frames decode at 1.0min")


class TestKnownBefore(_Scan):
    def test_a_file_that_passed_since_is_a_new_find_again(self):
        """A file that was still corrupt after a re-check isn't counted by the safety brake twice; one that was fine in
        between is."""
        self.put(media(3 * MB))
        broken = {"status": "corrupt", "detail": "no frames decode at 1.1min", "errors": 9}
        for result, counted in ((broken, 1), (broken, 0), (OK, 0), (broken, 1)):
            with mock.patch.object(checks, "deep_check", lambda *a: dict(result)):
                self.assertEqual(len(self.scan()["new_corrupt"]), counted)
            store.finish_rechecks(self.con)
            if result is OK:                 # (not asked for: its share of the files that are checked again)
                self.con.execute("UPDATE files SET deep_status=NULL, deep_at=NULL, verdict='pending'")
                self.con.commit()
            else:
                store.queue_recheck(self.con, [key_of(self.path)])
                store.start_queued_rechecks(self.con)

    def again(self, **cols):
        """A re-check of the file starts."""
        for col, v in cols.items():
            self.con.execute(f"UPDATE files SET {col}=?", (v,))
        store.queue_recheck(self.con, [key_of(self.path)])
        store.start_queued_rechecks(self.con)

    def test_a_finding_that_waits_to_be_read_again_is_no_news(self):
        """From another PC, or an earlier version: what counts is what this read finds."""
        for data, found in ((media(3 * MB), 0), (TestDamageOnlyTheFullReadFinds.HOLE, 1)):
            self.put(data)
            self.again(verdict="corrupt", probe_status="ok", deep_status="ok", hash_status="corrupt", queued=None,
                       hash_detail="5 MiB of the file are zero bytes", imported=1, hash=None)
            with self.assertLogs(engine.log, "INFO") as logs:
                stats = self.scan()
            self.assertEqual((len(stats["new_corrupt"]), len(stats["new_suspect"])), (found, 0))
            self.assertEqual([m for m in logs.output if m.endswith(": ")], [])
            self.assertEqual(self.row()["verdict"], "corrupt" if found else "ok")
            store.finish_rechecks(self.con)
            self.con.execute("DELETE FROM files")

    def test_a_suspect_file_stays_old_news(self):
        self.put(media(4 * MB) + bytes(MB) + media(3 * MB))
        self.assertEqual(len(self.scan()["new_suspect"]), 1)
        self.again()
        with self.assertLogs(engine.log, "INFO") as logs:
            self.assertEqual(self.scan()["new_suspect"], [])
        self.assertEqual([m for m in logs.output if "SUSPECT" in m], [])
        self.assertEqual(self.row()["verdict"], "suspect")

    def test_damage_known_before_you_marked_it(self):
        self.put(TestDamageOnlyTheFullReadFinds.HOLE)
        self.scan()
        store.set_override(self.con, key_of(self.path), "replace")
        self.again()
        store.set_override(self.con, key_of(self.path), None)
        self.assertEqual(self.scan()["new_corrupt"], [])

    def test_a_find_of_an_imported_file_made_here(self):
        """imported=2: a quick check on this PC found it, so a re-check doesn't find it for the first time."""
        self.put(media(3 * MB))
        self.again(verdict="corrupt", probe_status="corrupt", imported=2)
        self.assertEqual(self.row()["verdict_before"], "corrupt")

    def test_a_scan_cut_short_while_checking_again(self):
        """What was corrupt before doesn't set off the safety brake afterwards."""
        self.put(media(3 * MB))
        self.assertEqual(self.find(), 1)
        for known, counted in ((True, 0), (False, 1)):
            self.con.execute("DELETE FROM runs")
            self.con.execute("INSERT INTO runs(id, started, updated, status, stats) VALUES(1, ?, ?, 'interrupted', '{}')",
                             (now() - 60, now()))
            if known:
                self.again()
                self.find()
            else:
                store.finish_rechecks(self.con)
            self.assertEqual(engine.check_unbraked_runs(self.con, self.ctx), counted)

    def test_asked_again_before_it_was_read(self):
        """A finding from another PC that no check here has made yet stays that, however often you ask."""
        self.put(TestDamageOnlyTheFullReadFinds.HOLE)
        self.again(verdict="corrupt", probe_status="ok", deep_status="ok", hash_status="corrupt", queued=None, hash=None,
                   hash_detail="5 MiB of the file are zero bytes", imported=1)
        with mock.patch.object(checks, "full_read", side_effect=engine.proc.Aborted):
            self.assertEqual(self.scan()["new_corrupt"], [])
        store.finish_rechecks(self.con)
        self.again()
        self.assertEqual(len(self.scan()["new_corrupt"]), 1)

    def test_marked_files_after_the_upgrade(self):
        TestChecksumResults.old_finding(self, TestDamageOnlyTheFullReadFinds.HOLE, user_override="replace")
        self.assertEqual(self.scan()["new_corrupt"], [])

    def test_a_failed_check_is_said_beside_a_waiting_finding(self):
        self.put(media(3 * MB))
        self.again(verdict="suspect", probe_status="ok", deep_status="ok", hash_status="suspect", queued=None, hash=None,
                   hash_detail="zero bytes", imported=1)
        fails = {"status": "error", "detail": "it failed", "errors": 0}
        unread = {"status": "error", "detail": "couldn't read the file"}
        with mock.patch.object(checks, "deep_check", lambda *a: dict(fails)), \
                mock.patch.object(checks, "full_read", lambda *a, **k: dict(unread)):
            for night, new in enumerate((1, 0, 0)):                 # (once, not every night, and not for each check)
                self.con.execute("UPDATE files SET deep_at=deep_at-86400, hash_error_at=hash_error_at-86400")
                self.con.commit()
                self.assertEqual(len(self.scan()["new_suspect"]), new, night)

    def test_a_failed_check_makes_a_waiting_finding_no_new_one(self):
        """Corrupt on another PC, by a full read: a check that fails here finds nothing; the read does."""
        fails = {"status": "error", "detail": "it failed", "errors": 0}
        for check in ("probe", "deep_check"):
            self.put(TestDamageOnlyTheFullReadFinds.HOLE)
            self.again(verdict="corrupt", probe_status="ok", deep_status="ok", hash_status="corrupt", queued=None,
                       hash=None, hash_detail="5 MiB of the file are zero bytes", imported=1)
            with mock.patch.object(checks, check, lambda *a: dict(fails)):
                with mock.patch.object(checks, "full_read", side_effect=engine.proc.Aborted):
                    self.assertEqual(self.scan()["new_corrupt"], [], check)
            self.assertEqual(len(self.scan()["new_corrupt"]), 1, check)
            self.con.execute("DELETE FROM files")

    def test_a_recheck_that_fails_is_said(self):
        """Whichever check had found the damage."""
        for found in ("deep_status", "hash_status"):
            self.put(media(3 * MB))
            self.again(**{"verdict": "corrupt", "deep_status": "ok", found: "corrupt", "queued": None, "hash": None})
            with mock.patch.object(checks, "deep_check", lambda *a: {"status": "error", "detail": "it failed", "errors": 0}), \
                    self.assertLogs(engine.log, "INFO") as logs:
                stats = self.scan()
            self.assertEqual((stats["new_suspect"], stats["new_corrupt"]), ([], []))
            self.assertEqual(len([m for m in logs.output if "it failed" in m]), 1, (found, logs.output))
            self.con.execute("DELETE FROM files")

    def test_the_log_gives_the_reason(self):
        """Also when it isn't the check that just ran."""
        self.put(media(3 * MB))
        self.con.execute("UPDATE files SET plex_flag='Plex could not read it'")
        self.con.commit()
        with self.assertLogs(engine.log, "INFO") as logs:
            self.assertEqual(len(self.scan()["new_suspect"]), 1)
        self.assertTrue([m for m in logs.output if "SUSPECT" in m and "Plex could not read it" in m], logs.output)

    def test_the_log_says_that_you_marked_it(self):
        """A lesser finding isn't what makes such a file corrupt."""
        self.put(media(3 * MB))
        self.con.execute("UPDATE files SET user_override='replace'")
        self.con.commit()
        no_sound = {"status": "suspect", "detail": "no audio stream", "duration": 1200.0, "info": {}}
        with mock.patch.object(checks, "probe", lambda *a: dict(no_sound)), self.assertLogs(engine.log, "INFO") as logs:
            self.scan()
        said = [m for m in logs.output if ":CORRUPT [probe]" in m]
        self.assertEqual(len(said), 1, logs.output)
        self.assertIn("no audio stream; marked for replacement by you", said[0])

    def test_a_scan_cut_short_before_a_waiting_finding_was_read(self):
        """Found on another PC, and still to be read here: it doesn't count for the brake yet."""
        self.put(media(3 * MB))
        self.again(verdict="corrupt", probe_status="ok", deep_status="ok", hash_status="corrupt", queued=None, hash=None,
                   hash_detail="5 MiB of the file are zero bytes", imported=1)
        run = engine.RunRecord(self.con, "replace")
        with mock.patch.object(checks, "full_read", side_effect=engine.proc.Aborted):
            self.assertEqual(self.scan()["new_corrupt"], [])
        run.save({}, force=True)
        engine.mark_interrupted_runs(self.con)
        self.assertEqual(engine.check_unbraked_runs(self.con, self.ctx), 0)
        self.con.execute("UPDATE runs SET stats='{}'")              # (once another check here finds damage, it does)
        self.con.execute("UPDATE files SET deep_status='corrupt'")
        self.con.commit()
        self.assertEqual(engine.check_unbraked_runs(self.con, self.ctx), 1)

    def test_the_same_reason_in_other_words(self):
        """A replacement that was under way during the update."""
        said = "5 of 16 sampled blocks are all zero bytes "
        self.assertEqual(engine.signature(said + "(unwritten data: an incomplete download or copy)"),
                         engine.signature(said + "(missing data, often from an incomplete download or copy)"))

    def test_better_than_before_is_no_new_find(self):
        """Corrupt before; now only its missing sound is left to say, or the deep check hasn't got to it yet."""
        no_sound = {"status": "suspect", "detail": "no audio stream", "duration": 1200.0, "info": {}}
        for data, deep, verdict in ((media(3 * MB), OK, "suspect"), (media(4 * MB), self.BROKEN, "corrupt")):
            self.put(data)
            self.again(verdict="corrupt", probe_status="suspect", queued=None, hash=None,
                       **({"hash_status": "corrupt", "hash_detail": "zero bytes"} if deep is OK else
                          {"deep_status": "corrupt"}))
            with mock.patch.object(checks, "probe", lambda *a: dict(no_sound)), \
                    mock.patch.object(checks, "deep_check", lambda *a: dict(deep)), \
                    self.assertLogs(engine.log, "INFO") as logs:
                stats = self.scan()
            self.assertEqual((stats["new_suspect"], stats["new_corrupt"], self.row()["verdict"]), ([], [], verdict))
            self.assertEqual([m for m in logs.output if "SUSPECT" in m], [])
            self.con.execute("DELETE FROM files")

    def test_a_scan_cut_short_after_its_checks(self):
        """The brake has looked at its finds by then: that's saved at once, not with the end of the scan."""
        self.put(media(3 * MB))
        self.ctx.cfg["smart"]["enabled"] = False
        self.ctx.cfg["mode"] = "replace"
        with mock.patch.object(engine.store, "connect", side_effect=lambda *a, **k: self.fresh_con()), \
                mock.patch.object(engine, "sync_inventory", return_value={}), \
                mock.patch.object(engine, "sync_plex", return_value=0), \
                mock.patch.object(engine, "plan_replacements", side_effect=[[], KeyboardInterrupt]), \
                mock.patch.object(engine, "notify_run"), mock.patch.object(reports, "write_latest", return_value=""):
            try:
                engine.run(self.ctx, report_only=False, respect_hours=False)
            except BaseException:                       # noqa: BLE001 - (the app was closed)
                pass
        stats = json.loads(self.con.execute("SELECT stats FROM runs ORDER BY id DESC").fetchone()[0])
        self.assertTrue(stats.get("brake_checked"), stats)

    def test_a_sample_leaves_other_files_waiting(self):
        self.put(media(3 * MB))
        self.con.execute("UPDATE files SET queued='recheck'")
        self.assertEqual(engine._start_rechecks(self.con, ["another"]), 0)
        self.assertEqual(self.row()["queued"], "recheck")
        self.assertEqual(engine._start_rechecks(self.con, ["another", key_of(self.path)]), 1)

    BROKEN = {"status": "corrupt", "detail": "no frames decode at 1.1min", "errors": 9}

    def find(self):
        with mock.patch.object(checks, "deep_check", lambda *a: dict(self.BROKEN)):
            return len(self.scan()["new_corrupt"])

    def test_what_happened_on_another_pc_is_not_imported(self):
        """Corrupt there before a re-check: here it's still a new find, which the safety brake counts."""
        self.assertLessEqual({"verdict_before", "fresh_left"}, store.LOCAL_ONLY)
        self.put(media(3 * MB))
        self.con.execute("UPDATE files SET verdict='corrupt', deep_status='corrupt', probe_status='ok', imported=1, "
                         "queued='recheck'")
        self.con.commit()
        store.start_queued_rechecks(self.con)
        self.assertEqual(self.find(), 1)

    def test_damage_found_after_the_recheck_is_a_new_find(self):
        """The re-check ended as suspect; real damage weeks later counts."""
        self.put(TestDamageOnlyTheFullReadFinds.HOLE)
        self.scan()
        store.queue_recheck(self.con, [key_of(self.path)])
        store.start_queued_rechecks(self.con)
        with mock.patch.object(checks, "picture_broken_at", return_value=False):
            self.scan()
        store.finish_rechecks(self.con)
        self.assertEqual(self.row()["verdict"], "suspect")
        self.con.execute("UPDATE files SET deep_status=NULL")
        self.con.commit()
        self.assertEqual(self.find(), 1)

    def test_a_good_file_you_marked_is_a_new_find_later(self):
        self.put(media(3 * MB))
        self.scan()
        store.set_override(self.con, key_of(self.path), "replace")
        store.queue_recheck(self.con, [key_of(self.path)])
        store.start_queued_rechecks(self.con)
        self.assertEqual(self.find(), 1)

    def test_a_different_file_there_while_an_earlier_version_ran(self):
        """It cleared the results, but not what it doesn't know."""
        self.put(media(3 * MB))
        self.con.execute("UPDATE files SET verdict_before='corrupt', hash_again=1")
        self.con.commit()
        self.assertEqual(self.find(), 1)

    def test_a_scan_without_quick_checks_leaves_the_results(self):
        """Files waiting for a re-check keep their results until a scan that does it."""
        self.put(media(3 * MB))
        self.con.execute("UPDATE files SET verdict='corrupt', probe_status='corrupt', probe_detail='x', "
                         "queued='recheck'")
        self.con.commit()
        self.ctx.cfg["smart"]["enabled"] = False
        with mock.patch.object(engine.store, "connect", side_effect=lambda *a, **k: self.fresh_con()), \
                mock.patch.object(engine, "sync_inventory", return_value={}), \
                mock.patch.object(engine, "sync_plex", return_value=0), \
                mock.patch.object(engine, "notify_run"), mock.patch.object(reports, "write_latest", return_value=""):
            for only, verdict in (("checksums", "corrupt"), ("deep", "corrupt"), ("quick", "pending")):
                engine.run(self.ctx, report_only=True, respect_hours=False, only=only)
                self.assertEqual(self.row()["verdict"], verdict, only)

    def fresh_con(self):
        import sqlite3
        con = sqlite3.connect(self.con.execute("PRAGMA database_list").fetchone()[2])
        con.row_factory = sqlite3.Row
        return con

    def test_an_ignored_file_is_not_read_again(self):
        self.put(media(3 * MB))
        self.scan()
        self.con.execute("UPDATE files SET user_override='ignore', verdict='ignored', hash_status='corrupt', "
                         "hash_detail='x', hash_again=1")
        self.con.commit()
        self.assertEqual(self.scan()["fingerprinted"], 0)
        self.assertEqual(self.row()["hash_again"], 1)                    # (it is once you no longer ignore it)


class TestNamesThatCantBeSaved(_Scan):
    def test_they_are_left_out_and_the_rest_is_checked(self):
        """Windows allows half an emoji in a name (a long title cut short by a download program), a database doesn't:
        every scan ended there, before anything was checked."""
        self.put(media(3 * MB))
        lib, odd = os.path.dirname(self.path), "Clip \ud83c"
        os.makedirs(os.path.join(lib, odd))
        for name in (os.path.join(odd, "film.mkv"), odd + ".mkv", odd + ".mkv.part"):
            with open(os.path.join(lib, name), "wb") as f:
                f.write(media(3 * MB))
        with self.assertLogs("framemedic", "WARNING") as said:
            st = engine.sync_inventory(self.con, self.ctx)
        self.assertEqual((st["files"], st["new"], st["gone"], st["junk"]), (1, 0, 0, 0))
        self.assertEqual(sum("Clip \\ud83c" in line for line in said.output), 3, said.output)
        self.assertEqual(self.scan()["probed"], 1)


class TestADateInTheFuture(_Scan):
    FAR = time.time() + 70 * 365 * 86400

    def test_it_is_checked_and_can_be_replaced(self):
        self.put(media(3 * MB))
        os.utime(self.path, (self.FAR, self.FAR))
        engine.sync_inventory(self.con, self.ctx)
        month = now() - 30 * 86400
        self.con.execute("UPDATE files SET changed_at=?, first_seen=?", (month, month))
        self.con.commit()
        self.assertFalse(engine.is_new_row(self.row(), now() - 14 * 86400))
        self.assertEqual(self.scan()["probed"], 1)
        self.assertEqual(self.row()["verdict"], "ok")
        self.con.execute("UPDATE files SET deep_status='corrupt', verdict='corrupt'")
        self.con.commit()
        self.confirm({"status": "corrupt", "detail": "no frames decode", "errors": 0})
        self.assertEqual(self.plan()[0]["outcome"], "replaced")

    def test_one_just_found_still_waits(self):
        self.put(media(3 * MB))
        os.utime(self.path, (self.FAR, self.FAR))
        engine.sync_inventory(self.con, self.ctx)               # (changed_at: now)
        self.assertTrue(engine.is_new_row(self.row(), now() - 14 * 86400))
        self.assertEqual(self.scan()["probed"], 0)


if __name__ == "__main__":
    unittest.main()

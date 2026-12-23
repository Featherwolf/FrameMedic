"""0.4.2: zeros that belong to a file's layout aren't damage, smaller gaps and missing endings are found, damage is
confirmed where it was found, and a checksum that couldn't be read isn't passed over in silence."""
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

from framemedic import checks, engine, reports, settings, store  # noqa: E402
from framemedic.util import key_of, now  # noqa: E402
from test_replace_rules import _Rules  # noqa: E402

KB, MB = 1 << 10, 1 << 20
OK = {"status": "ok", "detail": "", "errors": 0}
INFO = {"video_index": 0, "fps": 24.0, "video": ["h264 1280x720"], "audio": ["aac 2ch"], "container": "matroska,webm"}


def media(n, seed=1):
    return random.Random(seed).randbytes(n).replace(b"\0", b"\1")


def el(ident: str, body: bytes, unknown=False) -> bytes:
    """A Matroska element (its size in 8 bytes, as muxers write big ones)."""
    size = b"\x01" + (b"\xff" * 7 if unknown else len(body).to_bytes(7, "big"))
    return bytes.fromhex(ident) + size + body


def mkv(*parts, unknown=False) -> bytes:
    return el("1A45DFA3", b"\x42\x82\x88matroska") + el("18538067", b"".join(parts), unknown)


def cluster(body):
    return el("1F43B675", body)


def void(n):
    return el("EC", bytes(n))


def box(kind: bytes, body: bytes, large=False) -> bytes:
    if large:
        return struct.pack(">I4sQ", 1, kind, len(body) + 16) + body
    return struct.pack(">I4s", len(body) + 8, kind) + body


FTYP = box(b"ftyp", b"isom\0\0\2\0isomiso2")


class _Files(unittest.TestCase):
    def setUp(self):
        self.cfg = engine.Context(settings.load()).cfg
        self.dir = tempfile.mkdtemp()

    def write(self, data, name="film.mkv"):
        p = os.path.join(self.dir, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def read(self, data, info=None, name="film.mkv"):
        return checks.full_read(self.cfg, self.write(data, name), 1200.0, info or INFO)


class TestZerosInTheWholeFile(_Files):
    def test_room_a_program_left_free_is_not_damage(self):
        good = {"a mkv void": mkv(void(5 * MB + 500), cluster(media(MB)), cluster(media(MB, 2))),
                "a void at the end": mkv(cluster(media(MB)), void(3 * MB)),
                "a mp4 free box": FTYP + box(b"free", bytes(5 * MB)) + box(b"mdat", media(MB)),
                "a mp4 skip box": FTYP + box(b"moov", media(5000)) + box(b"mdat", media(MB)) +
                box(b"skip", bytes(3 * MB)),
                "tables of zeros in the header": FTYP + box(b"moov", box(b"sdtp", bytes(300 * KB))) +
                box(b"mdat", media(MB), large=True)}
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
               "in a file of another kind": b"RIFF" + hole}
        for what, data in bad.items():
            with self.subTest(what):
                r = self.read(data)
                self.assertEqual(r["status"], "corrupt", r)
                self.assertIn("3 MiB of the file are zero bytes", r["detail"])
                self.assertGreaterEqual(checks.zero_blocks_sampled(self.write(data))["zero"], 2)

    def test_a_gap_of_one_missing_article_makes_a_file_suspect(self):
        for size in (200 * KB, 700 * KB, 1900 * KB):
            for at in (MB, MB + 12345, 3 * MB + 777):          # wherever it starts
                with self.subTest(size=size, at=at):
                    r = self.read(mkv(cluster(media(at) + bytes(size) + media(3 * MB, 2))))
                    self.assertEqual(r["status"], "suspect", r)
                    self.assertIn("zero bytes", r["detail"])

    def test_several_gaps_add_up(self):
        r = self.read(mkv(cluster(b"".join(media(MB, i) + bytes(700 * KB) for i in range(4)) + media(MB))))
        self.assertEqual(r["status"], "corrupt")
        self.assertIn("in 4 places", r["detail"])

    def test_a_few_zeros_are_nothing(self):
        self.assertEqual(self.read(mkv(cluster(media(MB) + bytes(60 * KB) + media(MB))))["status"], "ok")

    def test_silence_in_uncompressed_sound(self):
        data = FTYP + box(b"mdat", b"".join(media(300 * KB, i) + bytes(700 * KB) for i in range(8)))
        pcm = {**INFO, "audio": ["pcm_s24le 6ch"], "container": "mov,mp4,m4a,3gp,3g2,mj2"}
        self.assertEqual(self.read(data, pcm)["status"], "ok")
        self.assertEqual(self.read(data)["status"], "corrupt")
        whole = FTYP + box(b"mdat", media(MB) + bytes(4 * MB) + media(MB))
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
        with mock.patch.object(checks, "_last_packets", return_value={0: 1196.0, 1: 1199.9}):
            r = checks.cut_short(self.cfg, path, 1206.0, own)
        self.assertEqual(r["status"], "corrupt")
        self.assertIn("about 4 seconds early", r["detail"])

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


class TestConfirmingWhereItWasFound(_Files):
    def deep(self, errors_at, **kw):
        """A deep check of a file whose picture has errors only around one time."""
        opened = {"ok": True, "err": "", "audio": None, "notes": [], "streams": None}
        self.asked = []

        def decode(cfg, p, start, length, vidx, **k):
            self.asked.append(start)
            n = 40 if start <= errors_at < start + length else 0
            return {"start": start, "frames": int(24 * length), "errors": n, "video": n, "audio": 0, "resync": 0,
                    "sample": ["[h264] error while decoding MB 1 1"] * min(n, 3), "rc": 0, "timeout": False,
                    "flooded": False, "primed": False, "setup_missing": False, "setup_lines": 0, "open": "",
                    "detect": None}
        with mock.patch.object(checks, "open_report", return_value=opened), \
                mock.patch.object(checks, "decode_segment", decode):
            return checks.deep_check(self.cfg, self.write(media(MB)), 3600.0, dict(INFO), True, **kw)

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
            cmds.append(cmd)
            return 0, "", ("[h264 @ 0] error while decoding MB 1 1\n" * 40 if "1000.00" in cmd else ""), False
        opened = {"ok": True, "err": "", "audio": None, "notes": [], "streams": None}
        with mock.patch.object(checks, "run_tool", tool), mock.patch.object(checks, "open_report", return_value=opened):
            self.assertEqual(checks.confirm_errors(self.cfg, "x.mkv", 3600.0, 0, info=INFO), 0)
            self.assertEqual(checks.confirm_errors(self.cfg, "x.mkv", 3600.0, 0, info=INFO, at=[1000.0]), 40)
            self.assertEqual(checks.confirm_errors(self.cfg, "x.mkv", 3600.0, 0, info=INFO, at=[2000.0]), 0)
        self.assertTrue(all("repeat+error" in c for c in cmds))     # (a repeated message counts each time)


class TestJumpsBetweenKeyframes(_Files):
    """A recording (.ts) has no index: a jump can land between two keyframes, and nothing decodes until the next."""

    def deep(self, packets, keys, clock=50000.0, sound_to=0, **info):
        """packets: the picture's times; keys: the keyframes among them. A decode shows frames from a keyframe on."""
        def tool(cmd, *a, **k):
            if "format=start_time" in cmd:
                return 0, f"{clock}\n", "", False
            lo = float(cmd[cmd.index("-read_intervals") + 1].split("%")[0])
            return 0, "".join(f"{t + clock:.3f},{'K__' if t in keys else '___'}\n" for t in packets
                              if lo - 1 <= t + clock < lo + 40), "", False

        def decode(cfg, p, start, length, vidx, **k):
            if length <= 0:
                n = 12
            else:
                first = min((t for t in keys if t >= start - 0.2), default=1e9)
                n = sum(1 for t in packets if max(start, first) <= t < start + length) * 24
            return {"start": start, "frames": n, "errors": 0, "video": 0, "audio": 0, "resync": 0, "sample": [],
                    "rc": 0, "timeout": False, "flooded": False, "primed": bool(k.get("primed")),
                    "setup_missing": False, "setup_lines": 0, "open": "", "detect": None}
        opened = {"ok": True, "err": "", "audio": None, "notes": [], "streams": None}
        with mock.patch.object(checks, "open_report", return_value=opened), \
                mock.patch.object(checks, "decode_segment", decode), mock.patch.object(checks, "run_tool", tool), \
                mock.patch.object(checks, "_last_packets", return_value={0: float(max(packets)), 1: float(sound_to or max(packets))}):
            return checks.deep_check(self.cfg, self.write(media(MB), "a.ts"), 1200.0,
                                     {**INFO, "container": "mpegts", **info}, True)

    def test_a_good_recording_is_ok(self):
        for every in (1, 5, 10, 25):
            for seed in range(30):                             # (the samples' places are random)
                random.seed(seed)
                r = self.deep(range(1200), set(range(0, 1200, every)))
                self.assertEqual(r["status"], "ok", (every, seed, r))

    def test_a_picture_that_ends_before_the_sound(self):
        """The last look, just before the picture's own end, can land between keyframes too."""
        with mock.patch.object(checks.random, "uniform", lambda a, b: a):
            r = self.deep(range(975), set(range(0, 975, 25)), sound_to=1199, video_duration=1000.0)
        self.assertEqual(r["status"], "suspect", r)
        self.assertIn("no keyframe near the video's end", r["detail"])

    def test_one_without_keyframes_to_start_from_is_never_corrupt(self):
        r = self.deep(range(1200), {0})
        self.assertEqual(r["status"], "suspect", r)
        self.assertIn("no keyframe near", r["detail"])

    def test_missing_data_is_still_damage(self):
        gap = [t for t in range(1200) if not 300 <= t < 700]
        for seed in range(30):
            random.seed(seed)
            self.assertEqual(self.deep(gap, set(range(0, 1200, 10)))["status"], "corrupt", seed)


class _Scan(_Rules):
    """A real library folder; quick and deep checks pass, checksums are really read."""

    def setUp(self):
        super().setUp()
        for f in self.files[1:]:
            os.remove(f)
        self.path = self.files[0]
        self.files[:] = [self.path]
        self.confirm(OK)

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
        self.put(media(3 * MB))
        self.con.execute("UPDATE files SET probe_status='ok', deep_status='ok', hash_status='corrupt', "
                         "hash_detail='5 MiB of the file are zero bytes (unwritten data: ...)', verdict='corrupt'")
        self.con.execute("PRAGMA user_version=16")
        self.con.commit()
        con = store.connect()
        self.addCleanup(con.close)
        self.assertEqual(con.execute("SELECT queued FROM files").fetchone()[0], "recheck")
        con.execute("UPDATE files SET queued=NULL")
        con.commit()
        store.connect().close()                                 # (once only)
        self.assertIsNone(con.execute("SELECT queued FROM files").fetchone()[0])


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

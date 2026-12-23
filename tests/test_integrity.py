"""Checksums (bitrot), zero-filled data, runtime, content detection and junk files."""
import hashlib
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import checks, engine, proc, settings, store  # noqa: E402

from test_resume import _HomeCase, fake_probe  # noqa: E402


def _write(path, data: bytes):
    with open(path, "wb") as f:
        f.write(data)


class TestFingerprint(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        proc.ABORT.clear()

    def test_hash_and_zero_count(self):
        p = os.path.join(self.d, "a.bin")
        data = os.urandom(3 * 1024 * 1024) + bytes(2 * 1024 * 1024) + os.urandom(1024 * 1024)
        _write(p, data)
        r = checks.fingerprint(p, chunk=1024 * 1024)
        self.assertEqual(r["hash"], hashlib.sha256(data).hexdigest())
        self.assertEqual(r["zeros"], [(3 * 1024 * 1024, 2 * 1024 * 1024)])
        self.assertEqual(r["size"], len(data))

    def test_abort(self):
        p = os.path.join(self.d, "b.bin")
        _write(p, os.urandom(8 * 1024 * 1024))
        proc.ABORT.set()
        with self.assertRaises(proc.Aborted):
            checks.fingerprint(p, chunk=1024 * 1024)

    def test_zero_blocks_sampled(self):
        good = os.path.join(self.d, "good.bin")
        _write(good, os.urandom(4 * 1024 * 1024))
        self.assertEqual(checks.zero_blocks_sampled(good, 16)["zero"], 0)
        holey = os.path.join(self.d, "holey.bin")
        _write(holey, os.urandom(1024 * 1024) + bytes(3 * 1024 * 1024))
        r = checks.zero_blocks_sampled(holey, 16)
        self.assertGreaterEqual(r["zero"], 10)
        self.assertEqual(r["sampled"], 16)


class TestParsing(unittest.TestCase):
    def test_error_lines_with_level_tags(self):
        err = ("[h264 @ 0x1] [info] something normal\n"
               "[mov @ 0x2] [warning] stream 0, timescale not set\n"
               "[hevc @ 0x3] [error] The cu_qp_delta -34 is outside the valid range\n"
               "[matroska @ 0x4] [fatal] gave up\n")
        lines = checks.error_lines(err)
        self.assertEqual(len(lines), 2)
        self.assertNotIn("[error]", lines[0])
        self.assertEqual(checks.error_lines("[h264 @ 0x1] error while decoding MB\n"), ["[h264 @ 0x1] error while decoding MB"])

    def test_detections(self):
        err = ("[silencedetect @ X] [info] silence_start: 0\n"
               "[freezedetect @ X] [info] lavfi.freezedetect.freeze_start: 0.021\n"
               "[blackdetect @ X] [info] black_start:0.021 black_end:6.021 black_duration:6\n"
               "[silencedetect @ X] [info] silence_end: 6.3035 | silence_duration: 6.3035\n")
        d = checks.parse_detections(err, 6.0)
        self.assertAlmostEqual(d["black"], 6.0)
        self.assertAlmostEqual(d["frozen"], 5.979, places=2)       # no end: frozen until the end
        self.assertAlmostEqual(d["silent"], 6.0)
        self.assertEqual(checks.parse_detections("", 6.0), {"black": 0, "frozen": 0.0, "silent": 0.0})

    def test_content_problems_need_most_samples(self):
        cfg = {"content": {"detect_black": True, "detect_frozen": True, "detect_silence": True, "share": 0.6}}
        seg = lambda black: ({"detect": {"black": 6.0 if black else 0.0, "frozen": 0.0, "silent": 0.0},
                              "frames": 144}, 6.0, False)
        self.assertEqual(checks.content_problems(cfg, [seg(True), seg(False), seg(False), seg(False)]), [])
        self.assertEqual(checks.content_problems(cfg, [seg(True), seg(True), seg(True), seg(False)]),
                         ["the picture is black in 3 of 4 samples"])


class TestRuntimeAndJunk(unittest.TestCase):
    rc = {"suspect_below": 0.5, "corrupt_below": 0.25}

    def test_runtime(self):
        self.assertEqual(engine.classify_runtime(22 * 60, 22, self.rc)[0], "ok")
        self.assertEqual(engine.classify_runtime(44 * 60, 22, self.rc)[0], "ok")      # double episode
        self.assertEqual(engine.classify_runtime(11 * 60, 22, self.rc)[0], "ok")      # half: borderline ok
        self.assertEqual(engine.classify_runtime(9 * 60, 22, self.rc)[0], "suspect")
        self.assertEqual(engine.classify_runtime(90, 22, self.rc)[0], "corrupt")       # 1.5 min "sample"
        self.assertEqual(engine.classify_runtime(90, None, self.rc)[0], None)
        self.assertEqual(engine.classify_runtime(90, 2, self.rc)[0], None)             # unreliable metadata

    def test_junk_kind(self):
        cfg = {"junk": settings.DEFAULTS["junk"]}
        self.assertEqual(engine.junk_kind("Setup.EXE", cfg), "dangerous")
        self.assertEqual(engine.junk_kind("Movie (2020).mkv.lnk", cfg), "dangerous")
        self.assertEqual(engine.junk_kind("episode.mkv.part", cfg), "leftover")
        self.assertEqual(engine.junk_kind("movie.r00", cfg), "leftover")
        self.assertIsNone(engine.junk_kind("movie.en.srt", cfg))
        self.assertIsNone(engine.junk_kind("poster.jpg", cfg))

    def test_verdict_uses_new_checks(self):
        base = {"user_override": None, "probe_status": "ok", "deep_status": "ok", "plex_flag": None,
                "hash_status": None, "meta_status": None}
        self.assertEqual(store.compute_verdict(base), "ok")
        self.assertEqual(store.compute_verdict({**base, "hash_status": "suspect"}), "suspect")
        # runtime is advisory: even a far-too-short file is only reported, never replaced
        self.assertEqual(store.compute_verdict({**base, "meta_status": "corrupt"}), "suspect")


class TestBitrotEndToEnd(_HomeCase):
    def test_changed_checksum_is_flagged(self):
        for p in self.files:          # real-looking random content
            _write(p, os.urandom(256 * 1024))
            os.utime(p, (time.time() - 30 * 86400,) * 2)
        junk_exe = os.path.join(self.lib, "Show", "setup.exe")
        junk_part = os.path.join(self.lib, "Show", "Show - S01E99.mkv.part")
        _write(junk_exe, b"MZ")
        _write(junk_part, b"x")
        checks.probe = fake_probe
        checks.deep_check = lambda *a: {"status": "ok", "detail": "fake", "errors": 0}
        s = settings.load()
        s["fingerprint"]["verify_days"] = 30
        settings.save(s)
        st1 = engine.run(engine.Context(settings.load()), respect_hours=False)
        self.assertEqual(st1["fingerprinted"], 12)
        con = store.connect()
        self.assertEqual({r[0] for r in con.execute("SELECT kind FROM junk")}, {"dangerous", "leftover"})

        # flip one byte in one file, keeping its size and modified time
        victim = self.files[4]
        st = os.stat(victim)
        with open(victim, "r+b") as f:
            f.seek(1000)
            b = f.read(1)
            f.seek(1000)
            f.write(bytes([b[0] ^ 0xFF]))
        os.utime(victim, (st.st_atime, st.st_mtime))
        con.execute("UPDATE files SET hash_at=0")      # make every checksum due for re-verification
        con.commit()
        con.close()
        st2 = engine.run(engine.Context(settings.load()), respect_hours=False)
        self.assertEqual(st2["verified"], 12)
        self.assertEqual(st2["bitrot"], 1)
        con = store.connect()
        flagged = [r["path"] for r in con.execute("SELECT path FROM files WHERE verdict='suspect'")]
        self.assertEqual(flagged, [victim])
        detail = con.execute("SELECT hash_detail FROM files WHERE path=?", (victim,)).fetchone()[0]
        self.assertIn("bitrot", detail)


if __name__ == "__main__":
    unittest.main()

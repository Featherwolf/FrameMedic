"""0.4.2: which files are checked, and what the checks make of them."""
import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import engine  # noqa: E402
from framemedic.util import now  # noqa: E402
from test_replace_rules import _Rules  # noqa: E402

MB = 1 << 20
OK = {"status": "ok", "detail": "", "errors": 0}

def media(n, seed=1):
    return random.Random(seed).randbytes(n).replace(b"\0", b"\1")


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

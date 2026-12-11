"""0.3.0-beta.15, eleventh review round (blockers are only what this beta introduced or made worse).

Every Sonarr/Radarr record at a file's path counts before ownership is looked at, so two records are
ambiguous whatever they say they belong to; the final check before a delete compares the exact path; a
failure SMART found is cleared only by a SMART reading of that disk (Windows' basic view can't), a disk with no
report counts as not checked, and Check now records drive health the same way as each run."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
os.environ.setdefault("FRAMEMEDIC_TEST_VAULT", "1")   # keys stay in memory, never Credential Manager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _testenv  # noqa: E402,F401  (one temporary folder per test run, removed at the end)

from framemedic import clients, engine, smart, store  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestEveryRecordAtThePathCounts(unittest.TestCase):
    def test_sonarr_two_records_at_one_path_are_ambiguous(self):
        arr = clients.Arr("sonarr", "http://127.0.0.1:8989", "k" * 32)
        series = [{"id": 1, "path": r"D:\TV\Show", "title": "Show"}]
        files = [{"id": 8, "seriesId": 2, "path": r"D:\TV\Show\Film.mkv", "size": 5},     # says another series
                 {"id": 9, "seriesId": 1, "path": r"D:\TV\Show\film.mkv", "size": 5}]
        with mock.patch.object(arr, "series", return_value=series), \
                mock.patch.object(arr, "call", side_effect=lambda m, p, *a, **k: files if p == "/episodefile" else []):
            self.assertTrue(arr.match(r"D:\TV\Show\Film.mkv").get("ambiguous"))
        with mock.patch.object(arr, "series", return_value=series), \
                mock.patch.object(arr, "call", side_effect=lambda m, p, *a, **k: files[:1] if p == "/episodefile" else []):
            arr._epfiles.clear()
            self.assertIsNone(arr.match(r"D:\TV\Show\Film.mkv"))            # one, but another series': not acted on

    def test_radarr_two_records_at_one_path_are_ambiguous(self):
        arr = clients.Arr("radarr", "http://127.0.0.1:7878", "k" * 32)
        movies = [{"id": 1, "title": "A", "path": r"D:\Films\A", "movieFile": {"id": 8, "movieId": 2, "path": r"D:\Films\A\Film.mkv"}},
                  {"id": 3, "title": "B", "path": r"D:\Films\A", "movieFile": {"id": 9, "path": r"D:\Films\A\film.mkv"}}]
        with mock.patch.object(arr, "movies", return_value=movies):
            self.assertTrue(arr.match(r"D:\Films\A\Film.mkv").get("ambiguous"))
        with mock.patch.object(arr, "movies", return_value=movies[:1]):
            self.assertIsNone(arr.match(r"D:\Films\A\Film.mkv"))

    def test_the_last_check_before_a_delete_compares_the_exact_path(self):
        arr = mock.Mock(spec=["file_record", "name", "kind", "to_local"])
        arr.name, arr.kind = "Radarr", "radarr"
        arr.to_local.side_effect = lambda p: p
        arr.file_record.return_value = {"id": 9, "movieId": 3, "path": r"D:\Films\A\film.mkv", "size": 5}
        why = engine._arr_changed(arr, {"file_id": 9, "parent_id": 3, "item_ids": [3]}, {"path": r"D:\Films\A\Film.mkv", "size": 5})
        self.assertIn("changed", why)


class TestDriveFailuresClearedOnlyByWhatCanReassessThem(unittest.TestCase):
    PREV = [{"disk": "/dev/sda", "model": "M", "serial": "S1", "status": "failing", "detail": "SMART FAILED [smartctl]"}]

    def test_windows_healthy_never_clears_what_smart_found(self):
        new = [{"disk": "Disk 0", "serial": "S1", "status": "healthy", "source": "Windows"}]
        got = smart.keep_failures(self.PREV, new, complete=True)
        self.assertIn(("failing", "smartctl"), [(d["status"], d.get("source")) for d in got])

    def test_a_smart_reading_clears_it(self):
        new = [{"disk": "/dev/sda", "serial": "S1", "status": "healthy", "source": "smartctl"}]
        self.assertEqual([d["status"] for d in smart.keep_failures(self.PREV, new, complete=True)], ["healthy"])

    def test_a_disk_with_no_report_counts_as_not_checked(self):
        def run_tool(args, *a, **k):
            if "--scan-open" in args:
                return 0, '{"devices": [{"name": "/dev/sda"}]}', "", False
            return 0, "[]", "", False
        rep = {}
        with mock.patch.object(smart, "run_tool", side_effect=run_tool):
            smart._smartctl_disks("C:\\smartctl.exe", rep)
        self.assertFalse(rep["complete"])

    def test_check_now_records_the_same_way_as_each_run(self):
        src = open(os.path.join(ROOT, "src", "framemedic", "gui", "page_drives.py"), encoding="utf-8").read()
        self.assertIn("smart.check_and_record(con", src)
        self.assertNotIn("smart.record(con, smart.scan(", src)
        home = tempfile.mkdtemp(prefix="fm-b15r13-")
        old = os.environ.get("FRAMEMEDIC_HOME")
        os.environ["FRAMEMEDIC_HOME"] = home
        try:
            con = store.connect()
            smart.record(con, [{**self.PREV[0], "detail": "SMART FAILED", "source": "smartctl"}])
            with mock.patch.object(smart, "scan", side_effect=lambda s, rep: rep.update(complete=True) or
                                   [{"disk": "Disk 0", "serial": "S1", "status": "healthy", "source": "Windows"}]):
                disks, complete = smart.check_and_record(con, "C:\\smartctl.exe")
            self.assertIn("failing", [d["status"] for d in smart.latest(con)])
            con.close()
        finally:
            if old is None:
                os.environ.pop("FRAMEMEDIC_HOME", None)
            else:
                os.environ["FRAMEMEDIC_HOME"] = old


if __name__ == "__main__":
    unittest.main()

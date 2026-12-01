from datetime import datetime, timedelta
from pathlib import Path
import stat
import tempfile
import unittest

from my_fedora_center.activity_store import ActivityStore


class ActivityStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = ActivityStore(Path(self.directory.name) / "state" / "activity.sqlite3")

    def tearDown(self):
        self.store.close(); self.directory.cleanup()

    def test_readings_fold_into_one_row_per_minute(self):
        base = datetime(2026, 11, 15, 19, 0, 5)
        for second, cpu in ((0, 10.0), (20, 30.0), (40, 20.0)):
            self.store.add(base + timedelta(seconds=second), cpu, 40.0)
        self.store.add(base + timedelta(minutes=1), 5.0, 41.0)
        minutes = self.store.since(base - timedelta(hours=1))
        self.assertEqual(len(minutes), 2)
        self.assertEqual(minutes[0].at, datetime(2026, 11, 15, 19, 0))
        self.assertAlmostEqual(minutes[0].cpu_average, 20.0)
        self.assertEqual(minutes[0].cpu_peak, 30.0)
        self.assertEqual(minutes[0].samples, 3)

    def test_missing_values_are_skipped_not_stored_as_zero(self):
        self.store.add(datetime(2026, 11, 15, 19, 0), None, 40.0)
        self.assertEqual(self.store.since(datetime(2026, 11, 15)), [])

    def test_old_minutes_are_pruned_after_retention(self):
        now = datetime(2026, 11, 15, 19, 0)
        self.store.add(now - timedelta(days=8), 5.0, 30.0)
        self.store.add(now, 5.0, 30.0)
        self.assertEqual(self.store.prune(now), 1)
        self.assertEqual(len(self.store.since(now - timedelta(days=30))), 1)

    def test_store_is_private_to_the_user(self):
        path = self.store.path
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()

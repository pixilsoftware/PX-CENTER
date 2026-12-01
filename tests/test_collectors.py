import os
import unittest

from my_fedora_center.collectors import Metric, SystemCollector, _format_duration, _parse_cpu_totals
from my_fedora_center.dashboard_insights import usage_percentage as _usage_percentage


class CollectorTests(unittest.TestCase):
    def test_cpu_usage_uses_two_samples(self):
        samples = iter(("cpu  10 0 10 80 0\n", "cpu  20 0 20 120 0\n"))
        collector = SystemCollector(read_text=lambda _path: next(samples))
        self.assertEqual(collector.cpu_usage().value, "Ready")
        self.assertEqual(collector.cpu_usage().value, "33%")

    def test_snapshot_marks_missing_data_unavailable(self):
        def missing(_path):
            raise OSError("not readable")
        collector = SystemCollector(read_text=missing)
        self.assertFalse(collector.memory_usage().available)
        self.assertFalse(collector.uptime().available)

    def test_storage_uses_available_blocks(self):
        values = {"/proc/stat": "cpu  1 1 1 1\n", "/proc/meminfo": "MemTotal: 1000 kB\nMemAvailable: 250 kB\n", "/etc/os-release": "PRETTY_NAME=Fedora Test\n", "/proc/uptime": "3600.0 0.0\n"}
        result = os.statvfs_result((4096, 4096, 100, 25, 20, 0, 0, 0, 0, 255))
        collector = SystemCollector(read_text=values.__getitem__, statvfs=lambda _path: result)
        metric = collector.storage()
        self.assertEqual(metric.value, "81.9 kB")
        self.assertIn("80% of the main drive", metric.detail)

    def test_usage_percentage_uses_a_real_collector_value(self):
        collector = SystemCollector(read_text=lambda _path: "cpu  1 1 1 1\n")
        metric = collector.cpu_usage()
        self.assertIsNone(_usage_percentage(metric))
        self.assertEqual(_usage_percentage(Metric("CPU", "47%", "Measured now")), 47.0)

    def test_progress_bindings_cover_cpu_memory_and_used_storage(self):
        self.assertEqual(_usage_percentage(Metric("CPU usage", "28%", "Activity over the last moment")), 28.0)
        self.assertEqual(_usage_percentage(Metric("Memory", "61% used", "9.8 GB of 16.0 GB is in use")), 61.0)
        self.assertEqual(_usage_percentage(Metric("Available storage", "240.0 GB", "36% of the main drive is in use")), 36.0)
        self.assertIsNone(_usage_percentage(Metric("Memory", None, "Could not read memory information")))

    def test_parsing_and_uptime_formatting(self):
        self.assertEqual(_parse_cpu_totals("cpu  1 2 3 4 5\n"), (15, 9))
        self.assertEqual(_format_duration(90060), "1 day, 1 hour")


if __name__ == "__main__":
    unittest.main()

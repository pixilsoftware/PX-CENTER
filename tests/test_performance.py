import unittest
from unittest.mock import patch
from pathlib import Path

from my_fedora_center.performance import ProcessUse, top_processes


class PerformanceCollectorTests(unittest.TestCase):
    def test_collects_cpu_delta_and_resident_memory(self):
        samples = iter((
            {7: ("worker", 100, 4096), 8: ("gone", 20, 2048)},
            {7: ("worker", 120, 8192), 9: ("new", 5, 1024)},
        ))
        clock = iter((10.0, 11.0))
        # Passed in rather than patched: patching time.monotonic would also change it for other threads.
        rows = top_processes(interval=0, sleeper=lambda _: None, sampler=lambda: next(samples), clock=lambda: next(clock))
        self.assertEqual(rows, [ProcessUse(7, "worker", 20.0, 8192)])

    def test_inaccessible_process_directory_returns_no_rows(self):
        with patch.object(Path, "iterdir", side_effect=OSError("not readable")):
            self.assertEqual(top_processes(interval=0, sleeper=lambda _: None), [])

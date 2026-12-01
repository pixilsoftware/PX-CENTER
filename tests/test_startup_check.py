import subprocess
import unittest

from my_fedora_center.startup_check import StartupCollector


TIME = "Startup finished in 1.0s (firmware) + 2.0s (loader) + 3.0s (kernel) + 4.0s (userspace) = 10.0s graphical.target\n"
BLAME = "5.000s example.service\n2.000s other.service\n"
MIXED_TIME = "Startup finished in 1.0s (firmware) + 13.4s (kernel) + 1min 0.0s (userspace) = 1min 14.4s graphical.target\n"
MIXED_BLAME = "1min 14.171s dnf-makecache.service\n"


class StartupCollectorTests(unittest.TestCase):
    def test_successfully_parses_timing_and_services(self):
        outputs = iter((subprocess.CompletedProcess([], 0, TIME, ""), subprocess.CompletedProcess([], 0, BLAME, "")))
        result = StartupCollector(runner=lambda *_args, **_kwargs: next(outputs)).check()
        self.assertEqual(result.state, "ready")
        self.assertEqual(result.total_seconds, 10.0)
        self.assertEqual(len(result.phases), 4)
        self.assertEqual(result.services[0].name, "example.service")

    def test_handles_missing_tool_timeout_and_malformed_output(self):
        self.assertEqual(StartupCollector(runner=lambda *_a, **_k: (_ for _ in ()).throw(FileNotFoundError())).check().state, "unavailable")
        self.assertEqual(StartupCollector(runner=lambda *_a, **_k: (_ for _ in ()).throw(subprocess.TimeoutExpired([], 8))).check().state, "error")
        result = StartupCollector(runner=lambda *_a, **_k: subprocess.CompletedProcess([], 0, "not timing", "")).check()
        self.assertEqual(result.state, "error")

    def test_preserves_minutes_and_seconds_in_total_and_service(self):
        outputs = iter((subprocess.CompletedProcess([], 0, MIXED_TIME, ""), subprocess.CompletedProcess([], 0, MIXED_BLAME, "")))
        result = StartupCollector(runner=lambda *_a, **_k: next(outputs)).check()
        self.assertEqual(result.total_seconds, 74.4)
        self.assertAlmostEqual(result.services[0].seconds, 74.171)
        self.assertEqual(result.services[0].name, "dnf-makecache.service")


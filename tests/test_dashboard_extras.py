import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from px_center.dashboard_view import DashboardReadings, system_strip
from px_center.gpu_load import GpuMeter
from px_center.hardware import ComputerInfo
from px_center.collectors import Metric
from px_center.update_installer import HistoryEntry


def card(root: Path, name: str, files: dict) -> None:
    for relative, text in files.items():
        path = root / name / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)


class Strip(unittest.TestCase):
    def test_one_line_about_this_computer(self):
        r = DashboardReadings(metrics={"fedora": Metric("Fedora", "Fedora Linux 45"), "uptime": Metric("Uptime", "3 h 12 min")},
                              computer=ComputerInfo("LENOVO", "LENOVO ThinkPad X1", "Laptop", None, None),
                              changes=[HistoryEntry(datetime(2026, 12, 1, 9), "Upgraded 3 packages", 3, True)])
        self.assertEqual(system_strip(r, datetime(2026, 12, 3, 10)), "LENOVO ThinkPad X1 · Fedora Linux 45 · On for 3 h 12 min · Software last changed 2 days ago")
        r.computer = ComputerInfo("Framework", "Laptop 13", "Laptop", None, None); r.changes = [HistoryEntry(datetime(2026, 12, 3, 8), "x", 1, True)]
        self.assertTrue(system_strip(r, datetime(2026, 12, 3, 10)).startswith("Framework Laptop 13 · ")); self.assertTrue(system_strip(r, datetime(2026, 12, 3, 10)).endswith("today"))
        self.assertEqual(system_strip(DashboardReadings(), datetime(2026, 12, 3)), "")


class Graphics(unittest.TestCase):
    def setUp(self):
        self.drm = Path(tempfile.mkdtemp()); self.now = [100.0]

    def meter(self): return GpuMeter(self.drm, lambda: self.now[0])

    def test_amd_says_it_directly(self):
        card(self.drm, "card0", {"device/boot_vga": "1", "device/vendor": "0x1002", "device/gpu_busy_percent": "37"})
        load = self.meter().sample(); self.assertEqual((load.maker, load.busy, load.asleep), ("AMD", 37.0, False))

    def test_intel_busy_is_the_time_not_idle(self):
        card(self.drm, "card1", {"device/boot_vga": "1", "device/vendor": "0x8086", "gt/gt0/rc6_residency_ms": "1000"})
        meter = self.meter(); self.assertIsNone(meter.sample().busy)          # the first reading has nothing to compare with
        self.now[0] = 102.0; (self.drm / "card1/gt/gt0/rc6_residency_ms").write_text("2500")   # idle 1.5 s of 2 s
        self.assertAlmostEqual(meter.sample().busy, 25.0)

    def test_a_sleeping_card_is_not_woken(self):
        card(self.drm, "card0", {"device/boot_vga": "1", "device/vendor": "0x10de", "device/power/runtime_status": "suspended", "device/gpu_busy_percent": "90"})
        load = self.meter().sample(); self.assertTrue(load.asleep); self.assertIsNone(load.busy)
        self.assertIsNone(GpuMeter(Path(tempfile.mkdtemp())).sample())


if __name__ == "__main__":
    unittest.main()

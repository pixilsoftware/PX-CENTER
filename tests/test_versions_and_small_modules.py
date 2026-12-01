import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class VersionTests(unittest.TestCase):
    def test_every_file_names_the_same_version(self):
        from my_fedora_center import __version__
        spec = re.search(r"^Version:\s*(\S+)", (ROOT / "packaging/my-fedora-center.spec").read_text(), re.M).group(1)
        metainfo = re.search(r'<release version="([^"]+)"', (ROOT / "data/io.github.myfedoracenter.Dashboard.metainfo.xml").read_text()).group(1)
        extension = json.loads((ROOT / "shell-extension/my-fedora-center@myfedoracenter.github.io/metadata.json").read_text())["version-name"]
        self.assertEqual({__version__, spec, metainfo, extension}, {__version__})


class QuickReadingsTests(unittest.TestCase):
    def test_missing_values_are_never_shown_as_zero(self):
        from my_fedora_center.quick_readings import QuickReadings, describe
        rows = describe(QuickReadings())
        self.assertEqual([rows[key][0] for key in ("cpu", "memory", "network", "battery", "temperature", "storage")],
                         ["Unavailable", "Unavailable", "Offline", "…", "Unavailable", "…"])
        filled = describe(QuickReadings(cpu=42.4, memory=50.0, connection="Wi-Fi", download=2048, upload=10, has_battery=False, hottest=("CPU package", 61.2), drive_used=40.0, drive_free=10**9))
        self.assertEqual([filled[key][0] for key in ("cpu", "network", "battery", "temperature", "storage")], ["42%", "2.0 kB/s", "No battery", "61 °C", "40% used"])


class CustomizeTests(unittest.TestCase):
    def test_order_helpers(self):
        from my_fedora_center.dashboard_customize import full_order, move
        self.assertEqual(full_order(("wifi",), ("activity", "panel", "wifi")), ["wifi", "activity", "panel"])
        self.assertEqual(move(["a", "b", "c"], "b", -1), ["b", "a", "c"])
        self.assertEqual(move(["a", "b", "c"], "a", -1), ["a", "b", "c"])  # already first


if __name__ == "__main__":
    unittest.main()

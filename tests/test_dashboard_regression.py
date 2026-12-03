"""Dashboard guarantees, tested on the real widget."""
import os
from pathlib import Path
import tempfile
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

ROOT = Path(__file__).resolve().parents[1]  # tests run from any folder


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class DashboardTests(unittest.TestCase):
    def setUp(self):
        Adw.init()
        from px_center.dashboard_view import DashboardView
        self.view = DashboardView()

    def test_tiles_and_cards_use_the_shared_charts(self):
        from px_center.charts import ColumnChart, MeterList, RingGauge, SegmentedBar, Sparkline, TimeSeriesChart
        self.assertEqual(list(self.view.tiles), ["cpu", "memory", "storage", "battery", "network", "temperature", "gpu"])
        for ring in (self.view.cpu_ring, self.view.memory_ring, self.view.drive_meter, self.view.battery_meter, self.view.temperature_ring, self.view.gpu_ring): self.assertIsInstance(ring, RingGauge)   # a percentage is a ring
        self.assertIsInstance(self.view.network_spark, Sparkline)                                                                                      # a rate is a trend
        for chart, kind in ((self.view.activity_chart, TimeSeriesChart), (self.view.memory_bar, SegmentedBar),
                            (self.view.temperature_rows, MeterList), (self.view.process_rows, MeterList), (self.view.wifi_chart, ColumnChart)):
            self.assertIsInstance(chart, kind)

    def test_every_quick_look_row_opens_an_existing_page(self):
        from px_center.app import NAVIGATION_GROUPS
        pages = {name for _group, entries in NAVIGATION_GROUPS for name, _icon in entries}
        opened = []; self.view.navigate = opened.append
        for row in self.view.quick_rows.values():
            self.view._on_row_activated(self.view.quick_list, row)
        self.assertTrue(opened); self.assertLessEqual(set(opened), pages)


class DashboardStructureTests(unittest.TestCase):
    def test_manual_checks_are_never_started_from_the_dashboard(self):
        # Architectural guard: the Dashboard may only read results the user produced on those pages.
        source = (ROOT / "px_center/dashboard_view.py").read_text(encoding="utf-8")
        for collector in ("UpdateCollector", "JournalCollector", "StartupCollector"):
            self.assertNotIn(collector, source)

    def test_wifi_usage_is_read_only_when_tracking_already_created_its_store(self):
        from px_center.dashboard_view import DashboardView
        with tempfile.TemporaryDirectory() as directory:
            previous = os.environ.get("XDG_STATE_HOME"); os.environ["XDG_STATE_HOME"] = directory
            try:
                result = DashboardView._read_usage(None)
            finally:
                if previous is None: os.environ.pop("XDG_STATE_HOME")
                else: os.environ["XDG_STATE_HOME"] = previous
            self.assertIsNone(result["budget"]); self.assertIsNone(result["wifi_days"])
            self.assertFalse(any(Path(directory).rglob("*.sqlite3")))  # nothing was created


# These tests are about the pages themselves. Package work that happens to be running on the computer the tests run on
# (someone updating in a terminal) must not decide whether they pass, so nothing is looked for outside.
def setUpModule():
    from px_center import outside_changes, task_panel
    global _real_find, _real_holder
    _real_find = outside_changes.find; _real_holder = outside_changes.lock_holder
    outside_changes.find = lambda *_args, **_kwargs: None; outside_changes.lock_holder = lambda *_args, **_kwargs: None
    task_panel.CHANGES.stop_watching()


def tearDownModule():
    from px_center import outside_changes
    outside_changes.find = _real_find; outside_changes.lock_holder = _real_holder


if __name__ == "__main__":
    unittest.main()

from datetime import datetime, timedelta
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class ChartAccessibilityTests(unittest.TestCase):
    def setUp(self):
        Adw.init()

    def test_every_chart_is_an_image_for_assistive_technology(self):
        from my_fedora_center.charts import ColumnChart, MeterBar, SegmentedBar, Sparkline, TimeSeriesChart
        for chart in (Sparkline(), TimeSeriesChart(), ColumnChart(str), MeterBar(), SegmentedBar()):
            self.assertEqual(chart.get_accessible_role(), Gtk.AccessibleRole.IMG, type(chart).__name__)

    def test_a_tile_trend_is_one_unbroken_line_across_a_pause(self):
        from my_fedora_center.charts import Sparkline
        start = datetime(2026, 11, 15, 19, 0)
        chart = Sparkline()
        chart.set_points([(start, 5.0), (start + timedelta(seconds=2), 6.0), (start + timedelta(seconds=120), 7.0)])
        self.assertEqual(chart._places(), [0.0, 0.25, 1.0])                      # the 2-minute pause takes the room of one ordinary step, not most of the tile
        self.assertEqual(chart.tooltip_at(50, 10, 100, 34), "19:00:02 · 6%")     # every place on the line is a real reading, shown with its real time
        self.assertIn("5%", chart.tooltip_at(0, 10, 100, 34)); self.assertEqual(chart.tooltip_at(100, 10, 100, 34), "19:02:00 · 7%")

    def test_a_chart_with_a_time_axis_still_says_where_nothing_was_measured(self):
        from my_fedora_center.charts import TimeSeriesChart
        start = datetime(2026, 11, 15, 19, 0)
        chart = TimeSeriesChart()
        chart.set_series([("CPU", "series1", [(start, 5.0), (start + timedelta(seconds=2), 6.0), (start + timedelta(seconds=600), 7.0)])])
        middle = chart._left + (640 - chart._left - chart.RIGHT) / 2
        self.assertIn("no readings", chart.tooltip_at(middle, 50, 640, 220))     # the faint bridge is drawn, but the tooltip stays honest

    def test_saved_history_axis_spans_the_whole_window(self):
        from my_fedora_center.charts import TimeSeriesChart
        now = datetime(2026, 11, 15, 20, 31)
        chart = TimeSeriesChart()
        chart.set_series([("CPU", "series1", [(now - timedelta(minutes=2), 10.0), (now, 12.0)])], window=(now - timedelta(hours=24), now))
        self.assertEqual(chart._range(), (now - timedelta(hours=24), now))
        chart.set_series([("CPU", "series1", [(now - timedelta(minutes=2), 10.0), (now, 12.0)])])
        self.assertEqual(chart._range(), (now - timedelta(minutes=2), now))


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class ChartMemoryTests(unittest.TestCase):
    def test_replaced_charts_are_freed(self):
        import gc, weakref
        from gi.repository import GLib
        from my_fedora_center.charts import LegendList, MeterList
        window = Gtk.Window(); box = Gtk.Box(); window.set_child(box); window.present()
        meters = MeterList(); legend = LegendList(); box.append(meters); box.append(legend); refs = []
        for _round in range(10):
            meters.set_rows([(f"row {i}", 0.5, "50%", "") for i in range(4)]); legend.set_parts([("part", "series1", "1")])
            child = meters.get_first_child()
            while child: refs.append(weakref.ref(child)); child = child.get_next_sibling()
            for _ in range(10): GLib.MainContext.default().iteration(False)
        meters.set_rows([]); legend.set_parts([])
        for _ in range(20): GLib.MainContext.default().iteration(False)
        gc.collect(); window.destroy()
        self.assertEqual(sum(1 for ref in refs if ref() is not None), 0)


if __name__ == "__main__":
    unittest.main()

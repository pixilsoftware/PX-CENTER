import unittest

from my_fedora_center.design_system import normalized_percentage, percentage_of


class DesignSystemTests(unittest.TestCase):
    def test_percentage_helpers_cover_zero_full_unavailable_and_invalid_values(self):
        self.assertEqual(normalized_percentage(0), 0.0)
        self.assertEqual(normalized_percentage(100), 100.0)
        self.assertIsNone(normalized_percentage(-1))
        self.assertIsNone(normalized_percentage(101))
        self.assertIsNone(normalized_percentage(None))
        self.assertEqual(percentage_of(50, 100), 50.0)
        self.assertIsNone(percentage_of(1, 0))
        self.assertIsNone(percentage_of(None, 100))

    def test_capacity_health_is_independent_from_current_battery_charge(self):
        self.assertEqual(percentage_of(463, 1000), 46.3)
        self.assertEqual(normalized_percentage(100), 100.0)

    def test_unidentified_or_zero_thermal_values_remain_displayable(self):
        from my_fedora_center.hardware_view import HardwareView
        self.assertEqual(HardwareView._sensor_label("x86_pkg_temp"), "CPU package sensor (x86_pkg_temp)")
        self.assertEqual(HardwareView._sensor_label("BOD4"), "Unidentified sensor (BOD4)")
        self.assertEqual(HardwareView._sensor_label("B0D4"), "Processor thermal device (B0D4)")
        self.assertEqual(HardwareView._sensor_label("pch_skylake"), "Chipset (pch_skylake)")
        self.assertEqual(HardwareView._sensor_label("SEN2"), "Board sensor 2 (SEN2)")
        self.assertEqual(HardwareView._temperature_text(0), "0.0 °C")
        self.assertEqual(HardwareView._temperature_text(-4.5), "-4.5 °C")
        self.assertEqual(HardwareView._temperature_text(float("nan")), "Unavailable")

    def test_control_flow_reflows_without_selection(self):
        import gi
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk
        if not Gtk.init_check(): self.skipTest("no display available for GTK widgets")
        from my_fedora_center.design_system import make_control_flow
        flow = make_control_flow(max_children=3)
        self.assertEqual(flow.get_selection_mode(), Gtk.SelectionMode.NONE)
        self.assertEqual((flow.get_min_children_per_line(), flow.get_max_children_per_line()), (1, 3))


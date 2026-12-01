from pathlib import Path
import tempfile
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from my_fedora_center.sensors import MinMax, SensorCollector, format_value, near_limit


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)


class FakeSystem:
    def __init__(self):
        self.directory = tempfile.TemporaryDirectory(); root = Path(self.directory.name); self.root = root
        write(root, "hwmon/hwmon0/name", "coretemp\n"); write(root, "hwmon/hwmon0/temp1_input", "55000"); write(root, "hwmon/hwmon0/temp1_label", "Package id 0")
        write(root, "hwmon/hwmon0/temp1_max", "100000"); write(root, "hwmon/hwmon0/temp2_input", "101000"); write(root, "hwmon/hwmon0/temp2_crit", "100000")
        write(root, "hwmon/hwmon1/name", "amdgpu"); write(root, "hwmon/hwmon1/device/power/runtime_status", "suspended"); write(root, "hwmon/hwmon1/temp1_input", "40000")
        write(root, "hwmon/hwmon2/name", "nvme"); write(root, "hwmon/hwmon2/device/model", "Fast SSD"); write(root, "hwmon/hwmon2/temp1_input", "36000")
        write(root, "hwmon/hwmon2/temp1_max", "65261850"); write(root, "hwmon/hwmon2/in0_input", "12309"); write(root, "hwmon/hwmon2/fan1_input", "")
        write(root, "powercap/intel-rapl:0/name", "package-0"); write(root, "powercap/intel-rapl:0/energy_uj", "1000000")
        write(root, "cpu/cpu0/cpufreq/scaling_cur_freq", "2600000"); write(root, "cpu/cpu0/cpufreq/cpuinfo_max_freq", "3600000")
        self.now = [100.0]
        self.collector = SensorCollector(root / "hwmon", root / "powercap", root / "cpu", clock=lambda: self.now[0])


class SensorTests(unittest.TestCase):
    def setUp(self): self.fake = FakeSystem()
    def tearDown(self): self.fake.directory.cleanup()

    def test_devices_readings_limits_and_a_sleeping_gpu(self):
        devices = {device.name: device for device in self.fake.collector.sample()}
        self.assertEqual(list(devices)[:3], ["CPU cores", "Processor power", "Processor clocks"])  # processor first
        package = devices["CPU cores"].readings[0]
        self.assertEqual((package.label, package.value, package.high), ("Package id 0", 55.0, 100.0))
        self.assertTrue(near_limit(devices["CPU cores"].readings[1]))
        self.assertEqual(devices["AMD graphics"].readings, ()); self.assertIn("not woken up", devices["AMD graphics"].note)
        drive = devices["NVMe drive"]
        self.assertEqual(drive.detail, "Fast SSD")
        self.assertEqual([(item.kind, item.high) for item in drive.readings], [("temperature", None), ("voltage", None)])  # bogus limit and unreadable fan dropped
        self.assertEqual(devices["Processor clocks"].readings[0].value, 2600.0)

    def test_processor_power_needs_two_samples(self):
        first = {device.name: device for device in self.fake.collector.sample()}
        self.assertIsNone(first["Processor power"].readings[0].value)
        write(self.fake.root, "powercap/intel-rapl:0/energy_uj", "7000000"); self.fake.now[0] += 2
        second = {device.name: device for device in self.fake.collector.sample()}
        self.assertAlmostEqual(second["Processor power"].readings[0].value, 3.0)

    def test_min_max_and_reset(self):
        extremes = MinMax(); collector = self.fake.collector
        extremes.add(collector.sample()); write(self.fake.root, "hwmon/hwmon0/temp1_input", "70000"); extremes.add(collector.sample())
        key = "hwmon0/temp1_input"
        self.assertEqual((extremes.low[key], extremes.high[key]), (55.0, 70.0))
        extremes.reset(); self.assertEqual(extremes.high, {})

    def test_formatting(self):
        self.assertEqual([format_value(55, "°C"), format_value(2600, "MHz"), format_value(12.309, "V"), format_value(None, "W")], ["55.0 °C", "2,600 MHz", "12.309 V", "…"])


class PowerPermissionTests(unittest.TestCase):
    def test_a_counter_that_exists_but_may_not_be_read_is_a_permission_not_a_missing_feature(self):
        import os, tempfile
        from pathlib import Path
        from unittest import mock
        from my_fedora_center.sensors import SensorCollector
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector = SensorCollector(hwmon=root / "hwmon", powercap=root / "powercap")
            self.assertFalse(collector.power_locked())                      # no power counters at all
            zone = root / "powercap" / "intel-rapl:0"; zone.mkdir(parents=True)
            self.assertFalse(collector.power_locked())                      # a zone without a counter
            (zone / "energy_uj").write_text("123\n")
            self.assertFalse(collector.power_locked())                      # readable
            with mock.patch("my_fedora_center.sensors.os.access", return_value=False):
                self.assertTrue(collector.power_locked())                   # there, but not for this user


class OrganizeTests(unittest.TestCase):
    def setUp(self): self.fake = FakeSystem()
    def tearDown(self): self.fake.directory.cleanup()

    def test_main_readings_are_grouped_by_kind_and_the_rest_left_for_all_readings(self):
        from my_fedora_center.sensors import organize, temperature_scale
        write(self.fake.root, "hwmon/hwmon3/name", "acpitz"); write(self.fake.root, "hwmon/hwmon3/temp1_input", "30000")
        self.fake.collector.sample(); write(self.fake.root, "powercap/intel-rapl:0/energy_uj", "7000000"); self.fake.now[0] += 2
        overview = organize(self.fake.collector.sample())
        self.assertEqual([name for name, _reading in overview.temperatures], ["CPU package", "Temperature 2", "NVMe drive"])
        self.assertEqual(overview.gpu_asleep, "AMD graphics"); self.assertIsNone(overview.gpu)
        self.assertAlmostEqual(overview.package.value, 3.0)
        self.assertNotIn("hwmon3/temp1_input", overview.shown)  # ACPI zones stay in All readings
        self.assertEqual(temperature_scale(overview.temperatures), 100.0)


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class SensorsViewTests(unittest.TestCase):
    def test_page_shows_summary_temperature_bars_and_all_readings_updating_in_place(self):
        Adw.init(); fake = FakeSystem()
        from my_fedora_center.sensors_view import SensorsView
        view = SensorsView(fake.collector); view._show(fake.collector.sample())
        meter, value, _span = view._meters["hwmon0/temp1_input"]
        self.assertEqual(value.get_label(), "55 °C"); self.assertEqual(meter.limit, 100.0)
        self.assertTrue(view._meters["hwmon0/temp2_input"][1].get_label().startswith("⚠"))
        self.assertEqual(view.tiles["warmest"].value.get_label(), "101 °C")
        self.assertEqual(view.tiles["graphics"].value.get_label(), "Asleep")
        self.assertIn("at or above its limit", view.temperature_caption.get_label())
        cells = view._cells["hwmon0/temp1_input"]; first_card = view.all_box.get_first_child()
        write(fake.root, "hwmon/hwmon0/temp1_input", "60000"); view._show(fake.collector.sample())
        self.assertIs(view.all_box.get_first_child(), first_card)  # same sensors: labels update in place
        self.assertIs(view._meters["hwmon0/temp1_input"][0], meter)
        self.assertEqual((cells[0].get_label(), cells[1].get_label(), cells[2].get_label()), ("60.0 °C", "55.0 °C", "60.0 °C"))
        self.assertEqual(view._meters["hwmon0/temp1_input"][2].get_label(), "55–60")
        fake.directory.cleanup()


if __name__ == "__main__":
    unittest.main()

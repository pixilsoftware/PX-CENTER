from pathlib import Path
import tempfile
import threading
import unittest

from my_fedora_center.hardware import HardwareCollector


class HardwareCollectorTests(unittest.TestCase):
    def _collector(self, root: Path) -> HardwareCollector:
        proc = root / "proc"; sys = root / "sys"
        proc.mkdir(); sys.mkdir()
        return HardwareCollector(proc, sys)

    def test_cpu_and_memory_are_parsed_without_claiming_unknown_core_count(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector = self._collector(root)
            (root / "proc" / "cpuinfo").write_text("processor : 0\nmodel name : Example CPU\n\nprocessor : 1\nmodel name : Example CPU\n")
            (root / "proc" / "meminfo").write_text("MemTotal:       2048 kB\n")
            cpu = collector.cpu()
            self.assertEqual((cpu.model, cpu.logical_cpus, cpu.physical_cores), ("Example CPU", 2, None))
            self.assertEqual(collector.memory().total_bytes, 2048 * 1024)

    def test_physical_cores_require_reliable_cpu_topology(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector = self._collector(root)
            (root / "proc" / "cpuinfo").write_text("processor : 0\nphysical id : 0\ncore id : 0\n\nprocessor : 1\nphysical id : 0\ncore id : 0\n\nprocessor : 2\nphysical id : 0\ncore id : 1\n")
            self.assertEqual(collector.cpu().physical_cores, 2)

    def test_multiple_gpus_are_collected_from_drm_metadata(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector = self._collector(root)
            drm = root / "sys" / "class" / "drm"
            for name, vendor, device, driver in (("card0", "0x8086", "0x1234", "i915"), ("card1", "0x10de", "0x5678", "nvidia")):
                device_path = drm / name / "device"; device_path.mkdir(parents=True)
                (device_path / "vendor").write_text(vendor); (device_path / "device").write_text(device); (device_path / "uevent").write_text(f"DRIVER={driver}\n")
            gpus = collector.gpus()
            self.assertEqual([(gpu.adapter, gpu.vendor, gpu.driver) for gpu in gpus], [("card0", "Intel", "i915"), ("card1", "NVIDIA", "nvidia")])

    def test_no_battery_and_absent_sensors_are_normal(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector = self._collector(root)
            (root / "sys" / "class" / "power_supply").mkdir(parents=True)
            (root / "sys" / "class" / "thermal").mkdir(parents=True)
            self.assertEqual(collector.batteries(), ())
            self.assertEqual(collector.thermals(), ())

    def test_a_plugged_in_phone_or_a_mouse_is_not_this_computers_battery(self):
        from my_fedora_center.hardware import battery_power
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector = self._collector(root); supplies = root / "sys" / "class" / "power_supply"
            phone = supplies / "apple_mfi_fastcharge_1-8"; phone.mkdir(parents=True)
            (phone / "type").write_text("Battery\n"); (phone / "scope").write_text("Device\n")
            self.assertEqual(collector.batteries(), ())
            self.assertIsNone(battery_power(supplies))
            own = supplies / "BAT0"; own.mkdir()
            (own / "type").write_text("Battery\n"); (own / "capacity").write_text("70\n"); (own / "status").write_text("Full\n")
            self.assertEqual([item.name for item in collector.batteries()], ["BAT0"])

    def test_incomplete_battery_fields_and_thermal_values_are_handled(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector = self._collector(root)
            battery = root / "sys" / "class" / "power_supply" / "BAT0"; battery.mkdir(parents=True)
            (battery / "type").write_text("Battery\n"); (battery / "capacity").write_text("81\n"); (battery / "status").write_text("Discharging\n")
            thermal = root / "sys" / "class" / "thermal" / "thermal_zone0"; thermal.mkdir(parents=True)
            (thermal / "type").write_text("x86_pkg_temp\n"); (thermal / "temp").write_text("42500\n")
            item = collector.batteries()[0]
            self.assertEqual((item.percentage, item.status, item.health_percent), (81, "Discharging", None))
            self.assertIsNone(item.capacity_unit)
            self.assertEqual((collector.thermals()[0].name, collector.thermals()[0].celsius), ("x86_pkg_temp", 42.5))

    def test_capacity_health_and_cancellation_do_not_report_partial_as_fresh_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); collector = self._collector(root)
            battery = root / "sys" / "class" / "power_supply" / "BAT0"; battery.mkdir(parents=True)
            for name, value in (("type", "Battery"), ("energy_full_design", "5000"), ("energy_full", "4500")):
                (battery / name).write_text(value)
            self.assertEqual(collector.batteries()[0].health_percent, 90.0)
            self.assertEqual(collector.batteries()[0].capacity_unit, "uWh")
            cancelled = threading.Event(); cancelled.set()
            self.assertIsNone(collector.collect(cancelled))

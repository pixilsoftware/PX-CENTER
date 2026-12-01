"""Behavior of the Performance page: Resources (devices) and Apps (apps over processes)."""
from datetime import datetime
import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from my_fedora_center.app_processes import AppGroup, ProcessReading
from my_fedora_center.resources import CpuReading, DiskReading, GpuReading, InterfaceReading, MemoryReading, ResourceSnapshot

GB = 1024 ** 3


def process(pid, name, cpu, memory=100 * 1024 ** 2, parent=1, app=None, disk=None):
    return ProcessReading(pid, name, app, parent, cpu, memory, 0, disk, None if disk is None else 0.0)


def snapshot(intel=True):
    return ResourceSnapshot(
        datetime(2026, 11, 15, 21, 0),
        CpuReading("Test CPU", 25.0, (50.0, 0.0), 2600.0, 3600.0, 70.0),
        MemoryReading(32 * GB, 12 * GB, 15 * GB, 5 * GB, 8 * GB, 0),
        (DiskReading("nvme0n1", "Fast Disk", 2.0, 1024.0, 2048.0, 10 * GB, 20 * GB, 42.0),),
        (InterfaceReading("wlp2s0", "Wireless", "aa:bb", True, 4096.0, 1024.0, GB, GB), InterfaceReading("enp0s31f6", "Wired", "cc:dd", False, 0.0, 0.0, 0, 0)),
        (GpuReading("card1", "i915", "Intel UHD", None, 300.0, 1100.0, None, None, None),) if intel else ())


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class PerformancePageTests(unittest.TestCase):
    def setUp(self):
        Adw.init()

    def test_only_the_visible_tab_samples_and_only_while_open(self):
        from my_fedora_center.performance_view import PerformanceView
        view = PerformanceView(); calls = []
        view.resources.set_monitoring = lambda active: calls.append(("resources", active))
        view.apps.set_monitoring = lambda active: calls.append(("apps", active))
        view.set_monitoring(True)
        self.assertEqual(calls[-2:], [("resources", True), ("apps", False)])
        view.stack.set_visible_child_name("apps")
        self.assertEqual(calls[-2:], [("resources", False), ("apps", True)])
        view.set_monitoring(False)
        self.assertEqual(calls[-2:], [("resources", False), ("apps", False)])

    def test_resources_lists_each_device_and_labels_missing_gpu_utilization(self):
        from my_fedora_center.resources_view import ResourcesView
        view = ResourcesView()
        view._apply(snapshot(), None)
        self.assertEqual(list(view.devices), ["cpu", "memory", "disk:nvme0n1", "net:wlp2s0", "net:enp0s31f6", "gpu:card1"])
        self.assertFalse(view.devices["net:enp0s31f6"].available)
        gpu = view.devices["gpu:card1"]
        self.assertIn("Frequency", gpu.series)
        self.assertEqual(dict(gpu.facts)["Utilization"], "Not exposed by this driver")
        self.assertIn("not a utilization figure", gpu.caption)
        view.list.select_row(view._rows["disk:nvme0n1"])
        self.assertEqual(view.detail_title.get_label(), "NVMe")
        self.assertIsNone(view.chart.maximum)  # rates scale to the data, not to 100%

    def test_apps_keep_expansion_and_order_between_samples(self):
        from my_fedora_center.apps_view import AppsView
        view = AppsView()
        brave = AppGroup("brave-browser", "Brave", [process(10, "brave", 5.0, app="brave-browser"), process(11, "brave", 1.0, app="brave-browser")])
        view._show([*brave.processes, process(20, "cupsd", 0.5)], [brave], [process(20, "cupsd", 0.5)])
        rows = [view.tree.get_row(index) for index in range(view.tree.get_n_items())]
        self.assertEqual([row.get_item().name for row in rows], ["Apps (1)", "Brave", "Processes (1)", "cupsd"])
        brave_row = rows[1]; brave_row.set_expanded(True)
        faster = AppGroup("brave-browser", "Brave", [process(11, "brave", 9.0, app="brave-browser"), process(10, "brave", 2.0, app="brave-browser")])
        view._show([*faster.processes, process(20, "cupsd", 0.5)], [faster], [process(20, "cupsd", 0.5)])
        names = [view.tree.get_row(index).get_item().name for index in range(view.tree.get_n_items())]
        self.assertEqual(names[:4], ["Apps (1)", "Brave", "brave", "brave"])  # still expanded after the update
        self.assertEqual(view.tree.get_row(2).get_item().pid, "11")  # children re-ordered by CPU
        self.assertEqual(view.tree.get_row(1).get_item().cpu, "11.0%")
        self.assertEqual(view.processes_section.children.get_item(0).disk, "—")  # unreadable disk is not shown as zero


if __name__ == "__main__":
    unittest.main()

import unittest

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from my_fedora_center.disk_health import ATA, BAD, CAUTION, DRIVE, GOOD, NVME, UNKNOWN, DiskHealthCollector, assess_ata, assess_nvme

HEALTHY = {"avail_spare": 100, "spare_thresh": 5, "percent_used": 4, "media_errors": 0, "num_err_log_entries": 4037,
           "power_cycles": 1827, "unsafe_shutdowns": 119, "total_data_read": 10, "total_data_written": 20, "wctemp": 354, "cctemp": 355, "temp_sensors": [309, 311, 0]}


class AssessmentTests(unittest.TestCase):
    def test_healthy_nvme_is_good_and_error_log_entries_alone_do_not_count(self):
        self.assertEqual(assess_nvme(HEALTHY, [], 36.0, 80.9), (GOOD, 96, ()))

    def test_nvme_caution_and_bad_rules(self):
        status, _health, reasons = assess_nvme({**HEALTHY, "media_errors": 3}, [], 36.0, 80.9)
        self.assertEqual(status, CAUTION); self.assertIn("3 media errors", reasons[0])
        self.assertEqual(assess_nvme({**HEALTHY, "percent_used": 92}, [], 36.0, 80.9)[0], CAUTION)
        self.assertEqual(assess_nvme(HEALTHY, [], 82.0, 80.9)[0], CAUTION)
        self.assertEqual(assess_nvme({**HEALTHY, "avail_spare": 5}, [], 36.0, 80.9)[0], BAD)
        status, health, reasons = assess_nvme({**HEALTHY, "percent_used": 120}, ["readonly"], 36.0, 80.9)
        self.assertEqual((status, health), (BAD, 0)); self.assertIn("read-only", reasons[0])
        status, _health, reasons = assess_nvme({**HEALTHY, "percent_used": 104}, [], 36.0, 80.9)
        self.assertEqual(status, CAUTION); self.assertIn("all of its rated write life", reasons[0])  # an estimate, not a failure

    def test_ata_rules(self):
        self.assertEqual(assess_ata(False, [(5, "reallocated-sector-count", 0, 100, 100, 10, 0, 3, {})]), (GOOD, ()))
        status, reasons = assess_ata(False, [(197, "current-pending-sector", 0, 100, 100, 0, 8, 3, {})])
        self.assertEqual(status, CAUTION); self.assertIn("8 sectors waiting", reasons[0])
        self.assertEqual(assess_ata(True, [])[0], BAD)


def fake_bus(objects, attributes):
    def call(path, interface, method, _args, _reply):
        if method == "GetManagedObjects": return (objects,)
        if method == "SmartGetAttributes": return (attributes[path],)
        raise RuntimeError("org.freedesktop.UDisks2.Error.NotAuthorized: not authorized")
    return call


OBJECTS = {
    "/d/nvme": {DRIVE: {"Model": "Fast SSD", "Serial": "S1", "Revision": "1.0", "Size": 256 * 10 ** 9, "RotationRate": 0, "ConnectionBus": "", "Removable": False},
                NVME: {"SmartTemperature": 309, "SmartPowerOnHours": 1432, "SmartCriticalWarning": [], "SmartSelftestStatus": "success", "SmartSelftestPercentRemaining": -1}},
    "/d/usb": {DRIVE: {"Model": "Stick", "Size": 64 * 10 ** 9, "ConnectionBus": "usb", "Removable": True}},
    "/d/sata": {DRIVE: {"Model": "Old Disk", "Size": 10 ** 12, "RotationRate": 7200, "Removable": False},
                ATA: {"SmartSupported": True, "SmartEnabled": True, "SmartFailing": False, "SmartTemperature": 313.15, "SmartPowerOnSeconds": 36000}},
    "/block/sda": {"org.freedesktop.UDisks2.Block": {}},
}


class CollectorTests(unittest.TestCase):
    def setUp(self):
        attributes = {"/d/nvme": HEALTHY, "/d/sata": [(197, "current-pending-sector", 0, 100, 100, 0, 2, 3, {})]}
        self.collector = DiskHealthCollector(fake_bus(OBJECTS, attributes))

    def test_scan_reads_every_drive_and_puts_removable_last(self):
        scan = self.collector.scan()
        self.assertEqual([drive.model for drive in scan.drives], ["Fast SSD", "Old Disk", "Stick"])
        nvme, sata, usb = scan.drives
        self.assertEqual((nvme.status, nvme.health_percent, nvme.temperature, nvme.warning_temperature), (GOOD, 96, 35.9, 80.9))
        self.assertEqual((sata.status, sata.power_on_hours, sata.rotational), (CAUTION, 10, True))
        self.assertEqual(usb.status, UNKNOWN); self.assertIn("USB", usb.smart_note); self.assertFalse(usb.can_selftest)

    def test_selftest_permission_refusal_is_explained(self):
        self.assertEqual(self.collector.start_selftest(self.collector.scan().drives[0]), "Permission was not granted.")

    def test_missing_udisks_gives_a_message_not_a_crash(self):
        def broken(*_args): raise OSError("no system bus")
        scan = DiskHealthCollector(broken).scan()
        self.assertEqual(scan.drives, ()); self.assertIn("unavailable", scan.message)


@unittest.skipUnless(Gtk.init_check(), "no display available for GTK widgets")
class ViewTests(unittest.TestCase):
    def test_page_shows_each_drive_and_the_selected_drives_details(self):
        Adw.init()
        from my_fedora_center.disk_health_view import DiskHealthView
        collector = DiskHealthCollector(fake_bus(OBJECTS, {"/d/nvme": HEALTHY, "/d/sata": []}))
        view = DiskHealthView(collector); view._show(collector.scan())
        tiles, child = [], view.drive_strip.get_first_child()
        while child: tiles.append(child.drive.model); child = child.get_next_sibling()
        self.assertEqual(tiles, ["Fast SSD", "Old Disk", "Stick"])
        self.assertIn("No drive reports a problem", view.status.get_label())
        self.assertIsNotNone(view.detail.get_first_child())

    def test_self_test_progress_and_result(self):
        Adw.init()
        from dataclasses import replace
        from my_fedora_center.disk_health_view import DiskHealthView
        collector = DiskHealthCollector(fake_bus(OBJECTS, {"/d/nvme": HEALTHY, "/d/sata": []}))
        drive = collector.scan().drives[0]
        view = DiskHealthView(collector)
        def labels(widget):
            child = widget.get_first_child(); found = []
            while child:
                if isinstance(child, Gtk.Label): found.append(child.get_label())
                found += labels(child); child = child.get_next_sibling()
            return found
        running = labels(view._selftest_card(replace(drive, selftest="inprogress", selftest_remaining=57)))
        self.assertIn("Self-test running: 43% done", running)
        self.assertIn("Starting the self-test…", labels(view._selftest_card(replace(drive, selftest="inprogress", selftest_remaining=100))))
        self.assertIn("The self-test passed.", labels(view._selftest_card(replace(drive, selftest="success"))))
        view._selftests[drive.object_path] = "inprogress"
        from my_fedora_center.disk_health import HealthScan
        from datetime import datetime
        view._show(HealthScan(datetime.now(), (replace(drive, selftest="success"),)))
        self.assertEqual(view._selftests[drive.object_path], "success")  # the finish was noticed
        view._stop_polling()


class AdministratorReadTests(unittest.TestCase):
    """A drive in a USB adapter: its report is read once with administrator rights, only when asked."""

    def drive(self, **changes):
        from dataclasses import replace
        from my_fedora_center.disk_health import NO_REPORT_NOTE, DiskHealthCollector
        common = dict(object_path="/org/freedesktop/UDisks2/drives/X", model="SKHynix_HFM512", serial="NY07", firmware="", size=512_000_000_000, removable=False, rotational=None)
        return replace(DiskHealthCollector._no_smart(common, "USB", NO_REPORT_NOTE), **{"device": "/dev/sda", **changes})

    def test_the_command_only_reads_and_only_whole_drives_are_accepted(self):
        from my_fedora_center.disk_health import smartctl_command
        self.assertEqual(smartctl_command("/dev/sda", "/usr/sbin/smartctl"), ("pkexec", "/usr/sbin/smartctl", "--json", "--all", "--", "/dev/sda"))
        for odd in ("/dev/sda1", "/dev/sda; rm -rf /", "sda", "/dev/../etc/passwd", "", "/dev/dm-0", "--set=aam,off"):
            with self.assertRaises(ValueError): smartctl_command(odd, "/usr/sbin/smartctl")

    def test_an_nvme_report_through_a_usb_adapter_is_judged_like_any_other_drive(self):
        from datetime import datetime
        from my_fedora_center.disk_health import BAD, GOOD, health_from_smartctl
        report = {"firmware_version": "11010C00", "temperature": {"current": 38},
                  "nvme_smart_health_information_log": {"critical_warning": 0, "temperature": 38, "available_spare": 100, "available_spare_threshold": 10, "percentage_used": 7,
                                                        "data_units_read": 2_000_000, "data_units_written": 1_000_000, "power_cycles": 812, "power_on_hours": 4321,
                                                        "unsafe_shutdowns": 40, "media_errors": 0, "num_err_log_entries": 3, "temperature_sensors": [38, 41]}}
        drive = health_from_smartctl(self.drive(), report, datetime(2026, 11, 17, 16, 30))
        self.assertEqual((drive.status, drive.health_percent, drive.temperature, drive.power_on_hours, drive.power_cycles, drive.firmware), (GOOD, 93, 38.0, 4321, 812, "11010C00"))
        self.assertEqual((drive.data_read, drive.data_written, drive.rotational), (1_024_000_000_000, 512_000_000_000, False))
        self.assertIn("administrator rights at 16:30", drive.smart_note); self.assertTrue(any(item.name == "Temperature sensor 2" for item in drive.details))
        worn = health_from_smartctl(self.drive(), {"nvme_smart_health_information_log": {"critical_warning": 0b1001, "percentage_used": 30}}, datetime(2026, 11, 17, 16, 30))
        self.assertEqual(worn.status, BAD); self.assertEqual(len(worn.reasons), 2)   # low spare and read-only, in plain words

    def test_a_sata_report_and_an_adapter_that_hands_over_nothing(self):
        from datetime import datetime
        from my_fedora_center.disk_health import BAD, CAUTION, UNKNOWN, health_from_smartctl
        now = datetime(2026, 11, 17, 16, 30)
        table = [{"id": 5, "name": "Reallocated_Sector_Ct", "value": 90, "worst": 90, "thresh": 10, "raw": {"value": 12}}, {"id": 9, "name": "Power_On_Hours", "value": 99, "worst": 99, "thresh": 0, "raw": {"value": 900}}]
        disk = health_from_smartctl(self.drive(), {"smart_status": {"passed": True}, "ata_smart_attributes": {"table": table}, "rotation_rate": 5400, "power_on_time": {"hours": 900}, "power_cycle_count": 50}, now)
        self.assertEqual((disk.status, disk.reasons, disk.rotational, disk.power_on_hours, disk.power_cycles), (CAUTION, ("12 reallocated sectors",), True, 900, 50))
        self.assertEqual(health_from_smartctl(self.drive(), {"smart_status": {"passed": False}}, now).status, BAD)
        silent = health_from_smartctl(self.drive(), {"smartctl": {"messages": [{"string": "/dev/sda: Unknown USB bridge [0x1234:0x5678]", "severity": "error"}]}}, now)
        self.assertEqual(silent.status, UNKNOWN); self.assertIn("even with administrator rights", silent.smart_note); self.assertIn("Unknown USB bridge", silent.smart_note)

    def test_refusals_and_broken_answers_become_plain_messages(self):
        import subprocess
        from unittest import mock
        from my_fedora_center import disk_health
        from my_fedora_center.disk_health import GOOD, admin_read_reason, read_with_admin
        answer = lambda code, text: (lambda command, **_options: subprocess.CompletedProcess(command, code, text, ""))
        with mock.patch.object(disk_health, "smartctl_path", return_value="/usr/sbin/smartctl"):
            self.assertIsNone(admin_read_reason(self.drive()))
            self.assertEqual(read_with_admin(self.drive(), answer(126, "")), (None, "Permission was not granted."))
            self.assertEqual(read_with_admin(self.drive(), answer(0, "not json"))[1], "The tool's answer could not be understood.")
            read, error = read_with_admin(self.drive(), answer(4, '{"nvme_smart_health_information_log": {"critical_warning": 0, "percentage_used": 1}}'))   # smartctl's exit code is flags, not failure
            self.assertIsNone(error); self.assertEqual(read.status, GOOD)
            self.assertIn("did not say where", admin_read_reason(self.drive(device="")))
            self.assertIn("already read", admin_read_reason(read))
        with mock.patch.object(disk_health, "smartctl_path", return_value=None):
            self.assertIn("smartmontools", admin_read_reason(self.drive())); self.assertEqual(read_with_admin(self.drive(), answer(0, "{}"))[0], None)

    def test_the_whole_drive_is_found_and_partitions_are_never_used(self):
        from my_fedora_center.disk_health import BLOCK, PARTITION, DiskHealthCollector
        device = lambda name: list(name.encode()) + [0]
        objects = {"/b/sda1": {BLOCK: {"Drive": "/d/usb", "Device": device("/dev/sda1")}, PARTITION: {}}, "/b/sda": {BLOCK: {"Drive": "/d/usb", "Device": device("/dev/sda")}},
                   "/b/loop0": {BLOCK: {"Drive": "/", "Device": device("/dev/loop0")}}, "/b/dm": {BLOCK: {"Drive": "/d/usb2", "Device": device("/dev/dm-0")}}}
        self.assertEqual(DiskHealthCollector._devices(objects), {"/d/usb": "/dev/sda"})


if __name__ == "__main__":
    unittest.main()

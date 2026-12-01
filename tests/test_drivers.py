"""Drivers page: which parts are judged, what counts as working, and how kernels are compared."""
import subprocess
import tempfile
import unittest
from pathlib import Path


def make_sys(root: Path) -> Path:
    def pci(slot, kind, driver):
        device = root / "bus" / "pci" / "devices" / slot; device.mkdir(parents=True); (device / "class").write_text(kind + "\n")
        if driver: (root / "drivers" / driver).mkdir(parents=True, exist_ok=True); (device / "driver").symlink_to(root / "drivers" / driver)
    pci("0000:00:02.0", "0x030000", "i915"); pci("0000:01:00.0", "0x030200", ""); pci("0000:02:00.0", "0x028000", "iwlwifi"); pci("0000:00:1f.3", "0x040380", "snd_hda_intel")
    pci("0000:00:1f.4", "0x0c0500", ""); pci("0000:3c:00.0", "0x010802", "nvme")   # an SMBus controller without a driver is normal and must not be listed
    usb = root / "bus" / "usb" / "devices"
    for name, kind, driver in (("1-7:1.0", "e0", "btusb"), ("1-7:1.1", "e0", "btusb"), ("1-9:1.0", "0e", ""), ("1-3:1.0", "03", "usbhid")):
        interface = usb / name; interface.mkdir(parents=True); (interface / "bInterfaceClass").write_text(kind + "\n")
        if driver: (root / "drivers" / driver).mkdir(parents=True, exist_ok=True); (interface / "driver").symlink_to(root / "drivers" / driver)
    (usb / "1-9").mkdir(); (usb / "1-9" / "product").write_text("HP HD Camera\n"); (usb / "1-7").mkdir()
    for module, marks in (("nvidia", "PO"), ("vboxdrv", "OE"), ("i915", ""), ("snd", "")):
        (root / "module" / module).mkdir(parents=True); (root / "module" / module / "taint").write_text(marks + "\n")
    return root


class DriverReadingTests(unittest.TestCase):
    def test_only_parts_a_person_notices_are_judged(self):
        from my_fedora_center.drivers import DriverReport, Kernels, outside_drivers, read_parts, summary
        with tempfile.TemporaryDirectory() as folder:
            root = make_sys(Path(folder))
            names = {"0000:00:02.0": ("Intel Corporation", "Kaby Lake-R GT2 [UHD Graphics 620]"), "0000:01:00.0": ("NVIDIA Corporation", "GP108M [GeForce MX150]"),
                     "0000:02:00.0": ("Intel Corporation", "Wireless-AC 9260 [Thunder Peak]")}
            parts = read_parts(root, names)
            self.assertEqual([(part.kind, part.name, part.driver) for part in parts],
                             [("Graphics", "Intel UHD Graphics 620", "i915"), ("Graphics", "NVIDIA GeForce MX150", ""), ("Wi-Fi", "Intel Wireless-AC 9260", "iwlwifi"),
                              ("Bluetooth", "Bluetooth adapter", "btusb"), ("Sound", "Sound part", "snd_hda_intel"), ("Camera", "HP HD Camera", ""), ("Storage", "Storage part", "nvme")])
            self.assertIn("built into the system", parts[0].note); self.assertEqual(parts[1].note, "")
            self.assertEqual(outside_drivers(root), ("nvidia", "vboxdrv"))
            report = DriverReport(parts, Kernels("7.3.3", ("7.3.3",)), outside_drivers(root), False)
            self.assertEqual(summary(report), "2 parts have no driver and so do not work: graphics (NVIDIA GeForce MX150), camera (HP HD Camera).")
            fine = DriverReport(tuple(part for part in parts if part.working), Kernels("7.3.3", ()), (), None)
            self.assertEqual(summary(fine), "All 5 parts that matter (graphics, network, sound, storage, USB) have a driver.")
            self.assertEqual(read_parts(Path(folder) / "nothing", {}), ()); self.assertIn("could not be listed", summary(DriverReport((), Kernels("x", ()), (), None)))

    def test_names_and_graphics_notes(self):
        from my_fedora_center.drivers import GRAPHICS_NOTES, pci_names, tidy_name
        self.assertEqual(tidy_name("Intel Corporation", "Wi-Fi 6 AX200"), "Intel Wi-Fi 6 AX200")
        self.assertEqual(tidy_name("Intel Corporation", "Kaby Lake-R GT2 [UHD Graphics 620]", True), "Intel UHD Graphics 620")
        self.assertEqual(tidy_name("Intel Corporation", "Odd [name [UHD Graphics 620]", True), "Intel UHD Graphics 620")   # the innermost everyday name
        self.assertEqual(tidy_name("Advanced Micro Devices, Inc. [AMD/ATI]", "Lexa PRO [Radeon 540/540X]", True), "AMD Radeon 540/540X")
        self.assertEqual(tidy_name("Intel Corporation", "Wireless-AC 9260 [Thunder Peak]"), "Intel Wireless-AC 9260")    # for other parts the bracket is a code name
        self.assertEqual(tidy_name("Samsung Electronics Co Ltd", "NVMe SSD Controller SM981/PM981/PM983"), "Samsung NVMe SSD Controller SM981/PM981/PM983")
        self.assertEqual(tidy_name("Realtek Semiconductor Co., Ltd.", "Device 1234"), "Realtek part"); self.assertEqual(tidy_name("", ""), "")
        listing = '0000:00:02.0 "VGA compatible controller" "Intel Corporation" "UHD Graphics 620" -r07 "Hewlett-Packard Company" "Device 83b2"\nbroken "line\n'
        self.assertEqual(pci_names(lambda arguments: subprocess.CompletedProcess(arguments, 0, listing, "")), {"0000:00:02.0": ("Intel Corporation", "UHD Graphics 620")})
        def missing(arguments): raise FileNotFoundError("lspci")
        self.assertEqual(pci_names(missing), {})
        self.assertIn("not offered from this app", GRAPHICS_NOTES["nouveau"])   # no NVIDIA installer is promised: it could not be tried on real hardware

    def test_kernels_are_compared_the_way_people_read_versions(self):
        from my_fedora_center.drivers import read_kernels, version_key
        self.assertGreater(version_key("7.2.13-200.fc44.x86_64"), version_key("7.2.9-201.fc44.x86_64"))
        listing = "7.2.9-201.fc44.x86_64\n7.2.13-200.fc44.x86_64\n7.3.3-200.fc44.x86_64\n"
        run = lambda arguments: subprocess.CompletedProcess(arguments, 0, listing, "")
        current = read_kernels(run, "7.3.3-200.fc44.x86_64")
        self.assertEqual(current.installed, ("7.3.3-200.fc44.x86_64", "7.2.13-200.fc44.x86_64", "7.2.9-201.fc44.x86_64")); self.assertFalse(current.restart_needed)
        behind = read_kernels(run, "7.2.13-200.fc44.x86_64")
        self.assertTrue(behind.restart_needed); self.assertEqual(behind.newest, "7.3.3-200.fc44.x86_64")
        def missing(arguments): raise FileNotFoundError("rpm")
        other = read_kernels(missing, "6.8.0-45-generic")
        self.assertEqual((other.installed, other.newest, other.restart_needed), ((), "6.8.0-45-generic", False))   # no package list (another distribution): no claim about newer versions


if __name__ == "__main__":
    unittest.main()
